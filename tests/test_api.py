from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from lead_radar.config import ConfigError, Settings
from lead_radar.contracts import QualifyRequest, QualifyResponse
from lead_radar.learning import Learner
from lead_radar.llm import BaselineModel
from lead_radar.osm_extract import FirmFinder, MapFile
from lead_radar.service import Qualifier
from lead_radar.store import SqliteStore
from lead_radar.website import SiteReader, fixture_resolver, fixture_transport
from tests.conftest import SITES_DIR, Clock
from tests.maps import AREA_ID, INSIDE, write_map

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
FIRM = {
    "source": "osm",
    "source_id": "node/1",
    "name": "Аудит Плюс",
    "category": "office=accountant",
    "website": "auditplus.com.ua",
}


class Exploding(Qualifier):
    async def qualify(self, request: QualifyRequest) -> QualifyResponse:
        raise RuntimeError("secret internal detail")


MAP_URL = "https://download.example/testland-latest.osm.pbf"


def unavailable(request: httpx.Request) -> httpx.Response:
    return httpx.Response(503)


def make_client(qualifier_class: type[Qualifier] = Qualifier, *, map_dir: Path) -> TestClient:
    """The app with saved websites, the rules baseline (the reviewer too), a database and the
    map files in `map_dir`; a map server that is down."""
    from lead_radar.api import create_app
    from lead_radar.config import PROFILES_DIR, load_profiles

    database = map_dir / "radar.sqlite3"

    @asynccontextmanager
    async def finder_factory(settings: Settings) -> AsyncIterator[FirmFinder]:
        with httpx.Client(transport=httpx.MockTransport(unavailable)) as http:
            found = MapFile(
                http, url=MAP_URL, directory=map_dir, max_age=timedelta(days=7), clock=Clock()
            )
            yield FirmFinder(found, map_dir / "scans")

    @asynccontextmanager
    async def factory(settings: Settings) -> AsyncIterator[Qualifier]:
        store = SqliteStore.open(database)
        async with httpx.AsyncClient(transport=fixture_transport(SITES_DIR)) as http:
            reader = SiteReader(http, user_agent="t", resolver=fixture_resolver(SITES_DIR))
            yield qualifier_class(
                profiles=load_profiles(PROFILES_DIR), website=reader, model=BaselineModel(),
                store=store, clock=Clock(),
            )  # fmt: skip
        store.close()

    @asynccontextmanager
    async def learner_factory(settings: Settings) -> AsyncIterator[Learner]:
        store = SqliteStore.open(database)  # its own connection, as in the service
        yield Learner(
            settings, profiles=load_profiles(PROFILES_DIR), store=store, model=BaselineModel(),
            reviewer=BaselineModel(), clock=Clock(),
        )  # fmt: skip
        store.close()

    return TestClient(
        create_app(Settings(api_token=SecretStr(TOKEN)), factory, finder_factory, learner_factory),
        raise_server_exceptions=False,
    )


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    write_map(tmp_path / "testland-latest.osm.pbf")
    with make_client(map_dir=tmp_path) as client:
        yield client


def test_health_needs_no_token(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["model"] == "baseline:rules-v1"
    assert response.headers["X-Request-Id"]


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Basic {TOKEN}"}]
)
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/profiles/automation-agency"),
        ("POST", "/api/v1/qualify"),
        ("POST", "/api/v1/firms"),
        ("POST", "/api/v1/learn"),
    ],
)
def test_every_api_route_needs_the_token(
    client: TestClient, headers: dict[str, str], method: str, path: str
) -> None:
    response = client.request(
        method,
        path,
        headers=headers,
        json={"profile": "automation-agency", "run_id": "r", "candidates": []},
    )
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_firms_of_an_area_come_from_the_map_file(client: TestClient) -> None:
    body = {"profile": "automation-agency", "area_relation_id": AREA_ID, "area_label": "Тест"}
    response = client.post("/api/v1/firms", headers=AUTH, json=body)
    assert response.status_code == 200
    data = response.json()
    assert [firm["source_id"] for firm in data["candidates"]] == list(INSIDE)
    assert data["candidates"][0]["city"] == "Тест"
    assert data["area_name"] == "Тестоград"
    assert data["map"]["data_time"] == "2026-12-05T21:20:00Z"


@pytest.mark.parametrize(
    ("body", "code", "detail"),
    [
        ({"profile": "nope", "area_relation_id": AREA_ID}, 404, "no profile named 'nope'"),
        ({"profile": "automation-agency", "area_relation_id": 5}, 422, "relation 5 is not in"),
        ({"profile": "automation-agency", "area_relation_id": 0}, 422, "greater than 0"),
        ({"profile": "automation-agency", "area_relation_id": "Kyiv"}, 422, "valid integer"),
    ],
)
def test_a_firm_search_that_cannot_be_done_says_why(
    client: TestClient, body: dict[str, object], code: int, detail: str
) -> None:
    response = client.post("/api/v1/firms", headers=AUTH, json=body)
    assert response.status_code == code
    assert detail in response.text


def test_a_map_that_cannot_be_downloaded_is_a_bad_gateway(tmp_path: Path) -> None:
    with make_client(map_dir=tmp_path) as client:
        response = client.post(
            "/api/v1/firms",
            headers=AUTH,
            json={"profile": "automation-agency", "area_relation_id": AREA_ID},
        )
    assert response.status_code == 502
    assert "testland-latest.osm.pbf.md5: HTTP 503" in response.json()["detail"]


def test_profile_tells_n8n_what_to_search(client: TestClient) -> None:
    response = client.get("/api/v1/profiles/automation-agency", headers=AUTH)
    assert response.status_code == 200
    assert response.json()["osm"][0] == {
        "tag": "office=accountant",
        "label": "accounting or audit firm",
    }
    assert client.get("/api/v1/profiles/nope", headers=AUTH).status_code == 404


def test_qualify_answers_per_firm(client: TestClient) -> None:
    body = {"profile": "automation-agency", "run_id": "n8n-17", "candidates": [FIRM]}
    response = client.post("/api/v1/qualify", headers=AUTH, json=body)
    assert response.status_code == 200
    data = response.json()
    assert data["counts"] == {"qualified": 1, "rejected": 0, "skipped": 0}
    assert data["results"][0]["key"] == "auditplus.com.ua"


@pytest.mark.parametrize(
    "body",
    [
        {"profile": "automation-agency", "run_id": "r", "candidates": [FIRM] * 26},
        {
            "profile": "automation-agency",
            "run_id": "r",
            "candidates": [{**FIRM, "category": "accountant"}],
        },
        {"profile": "automation-agency", "run_id": "r", "candidates": [{**FIRM, "extra": 1}]},
        {"profile": "Bad Name", "run_id": "r", "candidates": []},
        {"profile": "automation-agency", "run_id": "has space", "candidates": []},
    ],
)
def test_bad_requests_are_refused_before_any_work(
    client: TestClient, body: dict[str, object]
) -> None:
    assert client.post("/api/v1/qualify", headers=AUTH, json=body).status_code == 422


def test_unknown_profile_in_a_request_is_404(client: TestClient) -> None:
    body = {"profile": "nope", "run_id": "r", "candidates": []}
    assert client.post("/api/v1/qualify", headers=AUTH, json=body).status_code == 404


def test_a_body_over_the_limit_is_refused(client: TestClient) -> None:
    response = client.post(
        "/api/v1/qualify",
        headers={**AUTH, "Content-Type": "application/json"},
        content=b"x" * (600 * 1024),
    )
    assert response.status_code == 413


def test_an_internal_error_answers_500_without_details(tmp_path: Path) -> None:
    with make_client(Exploding, map_dir=tmp_path) as client:
        response = client.post(
            "/api/v1/qualify",
            headers=AUTH,
            json={"profile": "automation-agency", "run_id": "r", "candidates": []},
        )
    assert response.status_code == 500
    assert "secret" not in response.text
    assert response.json()["request_id"] == response.headers["X-Request-Id"]


@pytest.mark.parametrize("token", [None, "short"])
def test_the_app_will_not_start_without_a_long_token(token: str | None) -> None:
    from lead_radar.api import create_app

    with pytest.raises(ConfigError, match="at least 32 characters"):
        create_app(Settings(api_token=SecretStr(token) if token else None))


def test_after_a_run_the_service_learns_and_answers_with_a_note(client: TestClient) -> None:
    firms = [
        {**FIRM, "source_id": f"node/{number}", "website": site}
        for number, site in enumerate(["auditplus.com.ua", "lexpartners.ua", "smartflow.com.ua"])
    ]
    body = {"profile": "automation-agency", "run_id": "n8n-7", "candidates": firms}
    assert client.post("/api/v1/qualify", headers=AUTH, json=body).status_code == 200
    learn = {
        "profile": "automation-agency",
        "run_id": "n8n-7",
        "outcomes": [{"key": "lexpartners.ua", "stage": "Not a fit"}],
    }
    response = client.post("/api/v1/learn", headers=AUTH, json=learn)
    assert response.status_code == 200
    report = response.json()
    assert (report["reviewed"], report["review_model"], report["outcomes"]) == (
        3,
        "baseline:rules-v1",
        1,
    )
    # the reviewer agrees with the rules; the outcome says one qualified firm is no fit
    assert (report["references"], report["agreed"], report["false_leads"]) == (3, 2, 1)
    assert report["text"].startswith("<b>Lead radar learning</b> · automation-agency")


def test_learning_about_an_unknown_profile_is_404(client: TestClient) -> None:
    body = {"profile": "nope", "run_id": "n8n-7"}
    response = client.post("/api/v1/learn", headers=AUTH, json=body)
    assert response.status_code == 404
    assert "no profile named 'nope'" in response.text
