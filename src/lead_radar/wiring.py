"""The one place that chooses implementations: settings in, a ready Qualifier, FirmFinder and
Learner out. Also `doctor`, which checks each of those pieces on its own."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime, timedelta

import httpx
import openai
from openai import AsyncOpenAI

from lead_radar.config import ConfigError, ModelKind, ReviewerKind, Settings, load_profiles
from lead_radar.contracts import Lessons, ModelError, describe_error
from lead_radar.learning import Learner
from lead_radar.llm import BaselineModel, OllamaModel, OpenAIModel
from lead_radar.osm_extract import FirmFinder, MapError, MapFile
from lead_radar.service import Model, Qualifier, Store, Website
from lead_radar.store import SqliteStore, StoreError
from lead_radar.website import SiteReader, fixture_resolver, fixture_transport, resolve_host

# A map download: 15 s to connect, then no more than a minute without any data.
MAP_TIMEOUT = httpx.Timeout(60.0, connect=15.0)

log = logging.getLogger(__name__)


def utc_now() -> datetime:
    return datetime.now(tz=UTC)


async def open_model(settings: Settings, kind: ModelKind, stack: AsyncExitStack) -> Model:
    if kind == "baseline":
        return BaselineModel()
    if kind == "ollama":
        http = httpx.AsyncClient(
            base_url=settings.ollama_url,
            timeout=httpx.Timeout(settings.model_timeout_s, connect=5.0),
        )
        stack.push_async_callback(http.aclose)
        return OllamaModel(http, settings.ollama_model, num_ctx=settings.ollama_num_ctx)
    if settings.openai_api_key is None:
        raise ConfigError("the openai model needs OPENAI_API_KEY; or set LEAD_RADAR_MODEL")
    client = AsyncOpenAI(
        api_key=settings.openai_api_key.get_secret_value(),
        timeout=settings.model_timeout_s,
        max_retries=2,
    )
    stack.push_async_callback(client.close)
    return OpenAIModel(
        client,
        settings.openai_model,
        reasoning_effort=settings.openai_reasoning_effort,
        max_output_tokens=settings.openai_max_output_tokens,
    )


# The reviewer reasons at length; its calls get longer than the run's model timeout.
REVIEWER_TIMEOUT_S = 300.0


def reviewer_kind(settings: Settings) -> ReviewerKind:
    """The reviewer setting with "auto" settled: OpenAI when its key is set, else off."""
    if settings.reviewer == "auto":
        return "openai" if settings.openai_api_key is not None else "off"
    return settings.reviewer


async def open_reviewer(settings: Settings, stack: AsyncExitStack) -> Model | None:
    """The stronger model that judges firms again when lead-radar learns; None when off."""
    kind = reviewer_kind(settings)
    if kind == "off":
        return None
    if kind == "baseline":
        return BaselineModel()
    if settings.openai_api_key is None:
        raise ConfigError("the reviewer needs OPENAI_API_KEY; or set LEAD_RADAR_REVIEWER=off")
    client = AsyncOpenAI(
        api_key=settings.openai_api_key.get_secret_value(),
        timeout=REVIEWER_TIMEOUT_S,
        max_retries=2,
    )
    stack.push_async_callback(client.close)
    return OpenAIModel(
        client,
        settings.reviewer_openai_model,
        reasoning_effort=settings.reviewer_reasoning_effort,
        max_output_tokens=settings.reviewer_max_output_tokens,
    )


@asynccontextmanager
async def open_learner(
    settings: Settings, *, clock: Callable[[], datetime] = utc_now
) -> AsyncIterator[Learner]:
    """A Learner with the run's model, the reviewer and its own connection to the database."""
    async with AsyncExitStack() as stack:
        profiles = load_profiles(settings.profiles_dir)
        store = SqliteStore.open(settings.db_path)
        stack.callback(store.close)
        model = await open_model(settings, settings.model, stack)
        reviewer = await open_reviewer(settings, stack)
        yield Learner(
            settings, profiles=profiles, store=store, model=model, reviewer=reviewer, clock=clock
        )


def open_website(settings: Settings, stack: AsyncExitStack) -> SiteReader:
    if settings.web_fixtures is not None:
        if not settings.web_fixtures.is_dir():
            raise ConfigError(f"LEAD_RADAR_WEB_FIXTURES: {settings.web_fixtures} is not a folder")
        http = httpx.AsyncClient(transport=fixture_transport(settings.web_fixtures))
        resolver = fixture_resolver(settings.web_fixtures)
        log.warning("reading saved websites from %s, not the internet", settings.web_fixtures)
    else:
        http = httpx.AsyncClient(limits=httpx.Limits(max_connections=20))
        resolver = resolve_host
    stack.push_async_callback(http.aclose)
    return SiteReader(
        http,
        user_agent=settings.user_agent,
        resolver=resolver,
        max_pages=settings.max_pages,
        max_bytes=settings.max_page_bytes,
        timeout_s=settings.page_timeout_s,
    )


@asynccontextmanager
async def open_qualifier(
    settings: Settings,
    *,
    model_kind: ModelKind | None = None,
    store: Store | None = None,
    website: Website | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> AsyncIterator[Qualifier]:
    """A Qualifier with its clients and database; everything is closed on exit. The store and
    the website reader are made from the settings unless they are given."""
    async with AsyncExitStack() as stack:
        profiles = load_profiles(settings.profiles_dir)
        if store is None:
            sqlite = SqliteStore.open(settings.db_path)
            stack.callback(sqlite.close)
            store = sqlite
        model = await open_model(settings, model_kind or settings.model, stack)
        if website is None:
            website = open_website(settings, stack)
        log.info(
            "qualifier ready model=%s profiles=%s db=%s",
            model.name, ",".join(sorted(profiles)), settings.db_path,
        )  # fmt: skip
        yield Qualifier(
            profiles=profiles,
            website=website,
            model=model,
            store=store,
            clock=clock,
            concurrency=settings.concurrency,
            firm_timeout_s=settings.firm_timeout_s,
            model_calls=settings.model_calls,
        )


def map_file(settings: Settings, http: httpx.Client) -> MapFile:
    return MapFile(
        http,
        url=settings.map_url,
        directory=settings.map_dir,
        max_age=timedelta(days=settings.map_max_age_days),
        clock=utc_now,
    )


@asynccontextmanager
async def open_firm_finder(settings: Settings) -> AsyncIterator[FirmFinder]:
    """A FirmFinder with its download client; the client is closed on exit."""
    # MapFile follows redirects itself, only over https
    with httpx.Client(timeout=MAP_TIMEOUT, headers={"User-Agent": settings.user_agent}) as http:
        yield FirmFinder(map_file(settings, http), settings.map_dir / "scans")


async def doctor(settings: Settings) -> list[tuple[bool, str]]:
    """Each piece checked on its own: (ok, what was found)."""
    checks: list[tuple[bool, str]] = []
    token = settings.api_token.get_secret_value() if settings.api_token else ""
    checks.append(
        (len(token) >= 32, f"API token: {'set' if len(token) >= 32 else 'missing or short'}")
    )
    names: list[str] = []
    try:
        names = sorted(load_profiles(settings.profiles_dir))
        checks.append((True, f"profiles: {', '.join(names)}"))
    except ConfigError as error:
        checks.append((False, f"profiles: {error}"))
    try:
        store = SqliteStore.open(settings.db_path)
        counts = store.counts()
        lessons = {name: store.active_lessons(name) for name in names}
        store.close()
        checks.append((True, f"database {settings.db_path}: {counts}"))
        checks.append((True, _describe_lessons(lessons)))
    except (sqlite3.Error, StoreError, OSError) as error:
        checks.append((False, f"database {settings.db_path}: {error}"))
    checks.append(await _check_model(settings))
    checks.append(await _check_reviewer(settings))
    checks.append(_check_map(settings))
    source = settings.web_fixtures or "the internet"
    checks.append((True, f"websites: read from {source}"))
    return checks


def _describe_lessons(lessons: dict[str, Lessons | None]) -> str:
    in_use = [
        f"{name} set {found.set_id} ({len(found.items)})"
        for name, found in sorted(lessons.items())
        if found is not None
    ]
    return f"lessons: {', '.join(in_use)}" if in_use else "lessons: none in use yet"


async def _check_reviewer(settings: Settings) -> tuple[bool, str]:
    kind = reviewer_kind(settings)
    if kind != "openai":
        return True, f"reviewer: {kind}"
    if settings.openai_api_key is None:
        return False, "reviewer: needs OPENAI_API_KEY; or set LEAD_RADAR_REVIEWER=off"
    async with AsyncOpenAI(
        api_key=settings.openai_api_key.get_secret_value(), timeout=10.0, max_retries=1
    ) as client:
        try:
            await client.models.retrieve(settings.reviewer_openai_model)
        except openai.OpenAIError as error:
            return False, f"reviewer: {describe_error(error)}"
    return True, f"reviewer: OpenAI knows {settings.reviewer_openai_model}"


def _check_map(settings: Settings) -> tuple[bool, str]:
    """What map file is on disk; nothing is downloaded here."""
    with httpx.Client() as http:
        found = map_file(settings, http)
        try:
            copy = found.current()
        except MapError as error:
            return False, f"map: {error}"
    if copy is None:
        return True, f"map: none yet; the first search downloads {settings.map_url}"
    data = f", data of {copy.data_time:%Y-%m-%d %H:%M} UTC" if copy.data_time else ""
    # The copy is used until it is this old; the first search after that downloads a new one,
    # which takes about 23 minutes, so a live run should come before it.
    renewal = copy.downloaded_at + timedelta(days=settings.map_max_age_days)
    return True, (
        f"map: {copy.path}, downloaded {copy.downloaded_at:%Y-%m-%d}{data}; "
        f"the first search after {renewal:%Y-%m-%d %H:%M} UTC downloads a new one"
    )


async def _check_model(settings: Settings) -> tuple[bool, str]:
    if settings.model == "baseline":
        return True, "model: rules baseline (no model)"
    async with AsyncExitStack() as stack:
        try:
            model = await open_model(settings, settings.model, stack)
            if isinstance(model, OllamaModel):
                return True, f"model: {await model.check()}"
            client = AsyncOpenAI(
                api_key=settings.openai_api_key.get_secret_value()
                if settings.openai_api_key
                else "",
                timeout=10.0,
                max_retries=1,
            )
            stack.push_async_callback(client.close)
            await client.models.retrieve(settings.openai_model)
        except (ConfigError, ModelError) as error:
            return False, f"model: {error}"
        except openai.OpenAIError as error:
            return False, f"model: {describe_error(error)}"
    return True, f"model: OpenAI knows {settings.openai_model}"
