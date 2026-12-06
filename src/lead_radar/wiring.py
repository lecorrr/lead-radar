"""The one place that chooses implementations: settings in, a ready Qualifier out. Also `doctor`,
which checks each of those pieces on its own."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime

import httpx
import openai
from openai import AsyncOpenAI

from lead_radar.config import ConfigError, ModelKind, Settings, load_profiles
from lead_radar.contracts import ModelError
from lead_radar.llm import BaselineModel, OllamaModel, OpenAIModel, describe_error
from lead_radar.service import Model, Qualifier, Store
from lead_radar.store import SqliteStore, StoreError
from lead_radar.website import SiteReader, fixture_resolver, fixture_transport, resolve_host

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
    clock: Callable[[], datetime] = utc_now,
) -> AsyncIterator[Qualifier]:
    """A Qualifier with its clients and database; everything is closed on exit."""
    async with AsyncExitStack() as stack:
        profiles = load_profiles(settings.profiles_dir)
        if store is None:
            sqlite = SqliteStore.open(settings.db_path)
            stack.callback(sqlite.close)
            store = sqlite
        model = await open_model(settings, model_kind or settings.model, stack)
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
        )


async def doctor(settings: Settings) -> list[tuple[bool, str]]:
    """Each piece checked on its own: (ok, what was found)."""
    checks: list[tuple[bool, str]] = []
    token = settings.api_token.get_secret_value() if settings.api_token else ""
    checks.append(
        (len(token) >= 32, f"API token: {'set' if len(token) >= 32 else 'missing or short'}")
    )
    try:
        profiles = load_profiles(settings.profiles_dir)
        checks.append((True, f"profiles: {', '.join(sorted(profiles))}"))
    except ConfigError as error:
        checks.append((False, f"profiles: {error}"))
    try:
        store = SqliteStore.open(settings.db_path)
        counts = store.counts()
        store.close()
        checks.append((True, f"database {settings.db_path}: {counts}"))
    except (sqlite3.Error, StoreError, OSError) as error:
        checks.append((False, f"database {settings.db_path}: {error}"))
    checks.append(await _check_model(settings))
    source = settings.web_fixtures or "the internet"
    checks.append((True, f"websites: read from {source}"))
    return checks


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
