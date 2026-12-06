from __future__ import annotations

import hashlib
import logging
import os
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from lead_radar.contracts import Profile
from lead_radar.osm import AreaError
from lead_radar.osm_extract import (
    FirmFinder,
    MapError,
    MapFile,
    parse_data_time,
    progress,
    read_data_time,
    scan_area,
)
from tests.conftest import Clock
from tests.maps import AREA_ID, INSIDE, write_map

URL = "https://download.example/europe/testland-latest.osm.pbf"
TAGS = [
    "office=accountant",
    "office=lawyer",
    "office=insurance",
    "office=consulting",
]
NOW = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def map_bytes(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    return write_map(tmp_path_factory.mktemp("map") / "test.osm.pbf").read_bytes()


@pytest.fixture
def map_path(tmp_path: Path, map_bytes: bytes) -> Path:
    path = tmp_path / "test.osm.pbf"
    path.write_bytes(map_bytes)
    return path


def md5(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


Handler = Callable[[httpx.Request], httpx.Response]


def server(
    body: bytes, sums: list[str] | None = None, calls: list[str] | None = None
) -> httpx.Client:
    """A map server: the file, and its .md5 file (the sums in turn, then the right one)."""
    published = list(sums or [])
    seen = calls if calls is not None else []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if str(request.url) == URL:
            # streamed, without a length, as a large download may come
            return httpx.Response(200, content=iter([body[:1000], body[1000:]]))
        if str(request.url) == f"{URL}.md5":
            text = published.pop(0) if published else md5(body)
            return httpx.Response(200, text=f"{text}  testland-latest.osm.pbf\n")
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handle))


def no_server() -> httpx.Client:
    def handle(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"nothing should be downloaded, asked for {request.url}")

    return httpx.Client(transport=httpx.MockTransport(handle))


def map_file(http: httpx.Client, directory: Path, *, max_bytes: int = 10**9) -> MapFile:
    return MapFile(
        http,
        url=URL,
        directory=directory,
        max_age=timedelta(days=7),
        clock=Clock(NOW),
        max_bytes=max_bytes,
    )


def age(path: Path, days: float) -> None:
    stamp = (NOW - timedelta(days=days)).timestamp()
    os.utime(path, (stamp, stamp))


# --- reading the file --------------------------------------------------------------------


def test_the_area_and_the_tagged_objects_inside_it_are_read(map_path: Path) -> None:
    scan = scan_area(map_path, AREA_ID, TAGS)
    assert scan.area_name == "Тестоград"
    found = {f"{obj.kind}/{obj.id}": obj for obj in scan.objects}
    # inside without a website (1003) is the next step's to drop; in the hole, outside, untagged,
    # and a way whose nodes are missing (2003) are not here
    assert set(found) == {*INSIDE, "node/1003"}
    assert found["way/2001"].center == pytest.approx((30.81, 50.81))
    assert found["relation/3001"].center == pytest.approx((30.15, 50.85))
    assert found["node/1001"].tags["name"] == "Аудит Плюс"


@pytest.mark.parametrize(
    ("relation_id", "message"),
    [
        (5, "relation 5 is not in test.osm.pbf"),
        (422000, "relation 422000: 1 of 2 outline ways are not in test.osm.pbf"),
        (422001, "relation 422001: the outline has a gap after node 2"),
    ],
)
def test_an_area_that_cannot_be_drawn_says_why(
    map_path: Path, relation_id: int, message: str
) -> None:
    with pytest.raises(AreaError, match=message):
        scan_area(map_path, relation_id, TAGS)


def test_the_reader_keeps_few_blocks_in_memory_unless_told_otherwise(
    map_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OSMIUM_MAX_INPUT_QUEUE_SIZE", raising=False)
    monkeypatch.setenv("OSMIUM_MAX_OSMDATA_QUEUE_SIZE", "4")
    scan_area(map_path, AREA_ID, TAGS)
    assert os.environ["OSMIUM_MAX_INPUT_QUEUE_SIZE"] == "1"
    assert os.environ["OSMIUM_MAX_OSMDATA_QUEUE_SIZE"] == "4"


def test_the_data_time_comes_from_the_header(tmp_path: Path, map_path: Path) -> None:
    assert read_data_time(map_path) == datetime(2026, 12, 5, 21, 20, tzinfo=UTC)
    assert read_data_time(write_map(tmp_path / "plain.osm.pbf", data_time=None)) is None
    damaged = tmp_path / "damaged.osm.pbf"
    damaged.write_bytes(b"not a map")
    with pytest.raises(MapError, match=r"damaged\.osm\.pbf is not a readable OSM file"):
        read_data_time(damaged)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-12-05T21:20:00Z", datetime(2026, 12, 5, 21, 20, tzinfo=UTC)),
        ("2026-12-05T21:20:00", datetime(2026, 12, 5, 21, 20, tzinfo=UTC)),
        ("", None),
        ("yesterday", None),
    ],
)
def test_a_header_time_that_cannot_be_read_counts_as_none(
    value: str, expected: datetime | None
) -> None:
    assert parse_data_time(value) == expected


# --- keeping a copy ----------------------------------------------------------------------


def test_a_missing_map_is_downloaded_and_checked(tmp_path: Path, map_bytes: bytes) -> None:
    calls: list[str] = []
    found = map_file(server(map_bytes, calls=calls), tmp_path / "map")
    copy = found.ensure_fresh()
    assert copy.path == tmp_path / "map" / "testland-latest.osm.pbf"
    assert copy.path.read_bytes() == map_bytes
    assert copy.data_time == datetime(2026, 12, 5, 21, 20, tzinfo=UTC)
    assert calls == [
        "/europe/testland-latest.osm.pbf.md5",
        "/europe/testland-latest.osm.pbf",
        "/europe/testland-latest.osm.pbf.md5",
    ]
    assert [p.name for p in (tmp_path / "map").iterdir()] == ["testland-latest.osm.pbf"]


@pytest.mark.parametrize(
    ("done", "total", "text"),
    [
        (518_000_000, 882_000_000, "518 of 882 MB (58%)"),
        (882_000_000, 882_000_000, "882 of 882 MB (100%)"),
        (300_000_000, None, "300 MB so far"),
    ],
)
def test_download_progress_reads_as_megabytes_and_percent(
    done: int, total: int | None, text: str
) -> None:
    assert progress(done, total) == text


def test_a_download_logs_its_progress_and_speed(
    tmp_path: Path, map_bytes: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".md5"):
            return httpx.Response(200, text=f"{md5(map_bytes)}  x\n")
        return httpx.Response(200, content=map_bytes)  # with a Content-Length

    found = map_file(httpx.Client(transport=httpx.MockTransport(handle)), tmp_path)
    with caplog.at_level(logging.INFO, logger="lead_radar.osm_extract"):
        found.download()
    assert "map download: 0 of 0 MB (100%)" in caplog.text
    assert re.search(r"map downloaded url=\S+ bytes=\d+ seconds=\d+ mb_per_s=", caplog.text)


def test_a_fresh_copy_is_used_as_it_is(tmp_path: Path, map_bytes: bytes) -> None:
    found = map_file(no_server(), tmp_path)
    found.path.write_bytes(map_bytes)
    age(found.path, 6.9)
    copy = found.ensure_fresh()
    assert copy.downloaded_at == NOW - timedelta(days=6.9)


def test_a_copy_older_than_the_limit_is_replaced(tmp_path: Path, map_bytes: bytes) -> None:
    found = map_file(server(map_bytes), tmp_path)
    found.path.write_bytes(b"an old copy")
    age(found.path, 7.1)
    before = found.path.stat()
    copy = found.ensure_fresh()
    assert copy.path.read_bytes() == map_bytes
    assert copy.stamp != f"{before.st_size:x}-{before.st_mtime_ns:x}"


def test_a_file_that_changed_during_the_download_matches_the_later_sum(
    tmp_path: Path, map_bytes: bytes
) -> None:
    found = map_file(server(map_bytes, sums=["0" * 32]), tmp_path)
    assert found.ensure_fresh().path.read_bytes() == map_bytes


def broken_downloads(map_bytes: bytes) -> list[tuple[httpx.Client, int, str]]:
    def status(code: int, *, md5_code: int = 200) -> httpx.Client:
        def handle(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith(".md5"):
                return httpx.Response(md5_code, text=f"{md5(map_bytes)}  x\n")
            return httpx.Response(code, content=map_bytes)

        return httpx.Client(transport=httpx.MockTransport(handle))

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    garbage = b"<html>maintenance</html>"
    return [
        (server(map_bytes, sums=["0" * 32, "1" * 32]), 10**9, "does not match its .md5 file"),
        (server(map_bytes, sums=["not a sum"]), 10**9, "not an md5 sum"),
        (status(404, md5_code=404), 10**9, r"\.md5: HTTP 404; the map file needs a \.md5 file"),
        (status(503), 10**9, "testland-latest.osm.pbf: HTTP 503"),
        (server(map_bytes), 100, "more than 100 bytes"),
        (server(garbage), 10**9, "is not a readable OSM file"),
        (httpx.Client(transport=httpx.MockTransport(refused)), 10**9, "connection refused"),
    ]


@pytest.mark.parametrize("case", range(7))
def test_a_broken_download_never_replaces_a_copy(
    tmp_path: Path, map_bytes: bytes, case: int, caplog: pytest.LogCaptureFixture
) -> None:
    http, max_bytes, message = broken_downloads(map_bytes)[case]
    without = map_file(http, tmp_path / "none", max_bytes=max_bytes)
    with pytest.raises(MapError, match=message):
        without.ensure_fresh()
    assert list((tmp_path / "none").iterdir()) == []  # no part file is left behind

    http, max_bytes, message = broken_downloads(map_bytes)[case]
    stale = map_file(http, tmp_path / "old", max_bytes=max_bytes)
    stale.path.parent.mkdir()
    stale.path.write_bytes(map_bytes)
    age(stale.path, 30)
    with caplog.at_level(logging.WARNING):
        copy = stale.ensure_fresh()
    assert copy.downloaded_at == NOW - timedelta(days=30)
    assert "map refresh failed, keeping the copy" in caplog.text


def test_a_declared_size_over_the_limit_is_refused_before_reading(tmp_path: Path) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".md5"):
            return httpx.Response(200, text=f"{'a' * 32}  x\n")
        return httpx.Response(200, headers={"content-length": str(5 * 1024**3)}, content=b"x")

    found = map_file(httpx.Client(transport=httpx.MockTransport(handle)), tmp_path)
    with pytest.raises(MapError, match=r"5368709120 bytes, over 1000000000"):
        found.download()


def moved_and_downgraded(map_bytes: bytes, seen: list[str]) -> httpx.Client:
    """Redirects like Geofabrik's in December 2026: the file has moved into a folder, the
    redirect names plain http, and -latest stands for a dated file."""
    moved = "http://download.example/europe/testland/"
    secure = moved.replace("http://", "https://")

    def handle(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen.append(url)
        replies = {
            URL: httpx.Response(301, headers={"location": f"{moved}testland-latest.osm.pbf"}),
            f"{URL}.md5": httpx.Response(
                301, headers={"location": f"{moved}testland-latest.osm.pbf.md5"}
            ),
            f"{secure}testland-latest.osm.pbf": httpx.Response(
                307, headers={"location": f"{moved}testland-261205.osm.pbf"}
            ),
            f"{secure}testland-latest.osm.pbf.md5": httpx.Response(
                200, text=f"{md5(map_bytes)}  testland-latest.osm.pbf\n"
            ),
            f"{secure}testland-261205.osm.pbf": httpx.Response(200, content=map_bytes),
        }
        return replies.get(url, httpx.Response(404))

    return httpx.Client(transport=httpx.MockTransport(handle))


def test_redirects_are_followed_only_over_https(tmp_path: Path, map_bytes: bytes) -> None:
    seen: list[str] = []
    copy = map_file(moved_and_downgraded(map_bytes, seen), tmp_path).ensure_fresh()
    assert copy.path.read_bytes() == map_bytes
    assert "https://download.example/europe/testland/testland-261205.osm.pbf" in seen
    assert [url for url in seen if not url.startswith("https://")] == []


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (lambda: httpx.Response(302, headers={"location": URL}), "more than 5 redirects"),
        (lambda: httpx.Response(302), "HTTP 302 without a Location"),
        (
            lambda: httpx.Response(302, headers={"location": "ftp://download.example/x.osm.pbf"}),
            "not a web address",
        ),
    ],
)
def test_a_redirect_that_leads_nowhere_safe_is_refused(
    tmp_path: Path, reply: Callable[[], httpx.Response], message: str
) -> None:
    http = httpx.Client(transport=httpx.MockTransport(lambda request: reply()))
    with pytest.raises(MapError, match=message):
        map_file(http, tmp_path).download()


def test_only_old_leftover_downloads_are_cleared(tmp_path: Path, map_bytes: bytes) -> None:
    found = map_file(server(map_bytes), tmp_path)
    old = tmp_path / ".download-aaaa1111-testland-latest.osm.pbf"
    young = tmp_path / ".download-bbbb2222-testland-latest.osm.pbf"
    for leftover, days in ((old, 2), (young, 0.1)):
        leftover.write_bytes(b"part")
        age(leftover, days)
    found.download()
    assert not old.exists()
    assert young.exists()  # perhaps another process's download in progress


# --- searches ----------------------------------------------------------------------------


@pytest.fixture
def finder(tmp_path: Path, map_bytes: bytes) -> FirmFinder:
    found = map_file(no_server(), tmp_path)
    found.path.write_bytes(map_bytes)
    age(found.path, 1)
    return FirmFinder(found, tmp_path / "scans")


async def test_a_search_gives_the_firms_inside_the_area(
    finder: FirmFinder, profile: Profile
) -> None:
    response = await finder.find(profile, AREA_ID, None)
    assert [firm.source_id for firm in response.candidates] == list(INSIDE)
    assert response.area_name == "Тестоград"
    assert response.map.url == URL
    assert response.map.data_time == datetime(2026, 12, 5, 21, 20, tzinfo=UTC)
    cities = {firm.source_id: firm.city for firm in response.candidates}
    assert cities == {
        "node/1001": "Тестоград",
        "node/1002": "Бровари",
        "relation/3001": "Тестоград",
        "way/2001": "Тестоград",
    }
    labelled = await finder.find(profile, AREA_ID, "Тест")
    assert labelled.candidates[0].city == "Тест"


async def test_a_search_on_the_same_copy_reuses_the_saved_scan(
    finder: FirmFinder, profile: Profile, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await finder.find(profile, AREA_ID, None)

    def must_not_scan(*args: object) -> None:
        raise AssertionError("scanned again")

    monkeypatch.setattr("lead_radar.osm_extract.scan_area", must_not_scan)
    assert await finder.find(profile, AREA_ID, None) == first


async def test_a_damaged_saved_scan_is_redone(
    finder: FirmFinder, profile: Profile, caplog: pytest.LogCaptureFixture
) -> None:
    first = await finder.find(profile, AREA_ID, None)
    [saved] = (finder.map_file.path.parent / "scans").glob("*.json")
    saved.write_text('{"objects": [{"kind": "castle"}]}', encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert await finder.find(profile, AREA_ID, None) == first
    assert "cannot be read, scanning again" in caplog.text


async def test_a_new_copy_of_the_map_drops_the_older_scans(
    finder: FirmFinder, profile: Profile, map_bytes: bytes
) -> None:
    await finder.find(profile, AREA_ID, None)
    scans = finder.map_file.path.parent / "scans"
    [old] = scans.glob("*.json")
    finder.map_file.path.write_bytes(map_bytes)  # as a download would: same data, a new file
    age(finder.map_file.path, 0.5)
    await finder.find(profile, AREA_ID, None)
    [new] = scans.glob("*.json")
    assert new != old


async def test_a_damaged_copy_is_downloaded_again(
    tmp_path: Path, map_bytes: bytes, profile: Profile, caplog: pytest.LogCaptureFixture
) -> None:
    found = map_file(server(map_bytes), tmp_path)
    found.path.write_bytes(b"\x00\x00\x00\x0dOSMHeader, cut short")
    age(found.path, 1)
    with caplog.at_level(logging.WARNING):
        response = await FirmFinder(found, tmp_path / "scans").find(profile, AREA_ID, None)
    assert len(response.candidates) == len(INSIDE)
    assert re.search(r"is not a readable OSM file: .+; downloading it again", caplog.text)


async def test_a_map_file_that_fails_while_scanned_is_a_map_error(
    finder: FirmFinder, profile: Profile, monkeypatch: pytest.MonkeyPatch
) -> None:
    def damaged(*args: object) -> None:
        raise RuntimeError("PBF error: invalid blob")

    monkeypatch.setattr("lead_radar.osm_extract.scan_area", damaged)
    with pytest.raises(MapError, match="cannot be read: PBF error: invalid blob"):
        await finder.find(profile, AREA_ID, None)
