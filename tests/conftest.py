from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from lead_radar.config import PROFILES_DIR, PROJECT_ROOT, load_profiles
from lead_radar.contracts import Candidate, Profile
from lead_radar.llm import BaselineModel
from lead_radar.service import Model, Qualifier, Website
from lead_radar.store import SqliteStore
from lead_radar.website import SiteReader, fixture_resolver, fixture_transport

SITES_DIR = PROJECT_ROOT / "evals" / "sites"
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)


@pytest.fixture
def profiles() -> dict[str, Profile]:
    return load_profiles(PROFILES_DIR)


@pytest.fixture
def profile(profiles: dict[str, Profile]) -> Profile:
    return profiles["automation-agency"]


@pytest.fixture
def store() -> Iterator[SqliteStore]:
    store = SqliteStore.open(":memory:")
    yield store
    store.close()


@pytest.fixture
async def reader() -> AsyncIterator[SiteReader]:
    async with httpx.AsyncClient(transport=fixture_transport(SITES_DIR)) as http:
        yield SiteReader(http, user_agent="lead-radar-test", resolver=fixture_resolver(SITES_DIR))


def make_candidate(**overrides: object) -> Candidate:
    values: dict[str, object] = {
        "source": "osm",
        "source_id": "node/1001",
        "name": "Аудит Плюс",
        "category": "office=accountant",
        "website": "auditplus.com.ua",
        "city": "Київ",
    }
    values.update(overrides)
    return Candidate.model_validate(values)


class Clock:
    """A clock the test moves by hand."""

    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def make_qualifier(
    profiles: dict[str, Profile],
    reader: Website,
    store: SqliteStore,
    *,
    model: Model | None = None,
    clock: Clock | None = None,
    firm_timeout_s: float = 30.0,
    model_calls: int = 1,
) -> Qualifier:
    return Qualifier(
        profiles=profiles,
        website=reader,
        model=model or BaselineModel(),
        store=store,
        clock=clock or Clock(),
        concurrency=4,
        firm_timeout_s=firm_timeout_s,
        model_calls=model_calls,
    )


def site_path(host: str) -> Path:
    return SITES_DIR / host
