from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from lead_radar.contracts import SiteError
from lead_radar.website import SiteReader, fixture_resolver, fixture_transport
from tests.conftest import SITES_DIR

HTML = {"content-type": "text/html; charset=utf-8"}
Handler = Callable[[httpx.Request], httpx.Response]


async def public(host: str) -> list[str]:
    del host
    return ["93.184.215.14"]


def reader_for(handler: Handler, *, resolver=public, max_bytes: int = 1_500_000) -> SiteReader:  # type: ignore[no-untyped-def]
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return SiteReader(http, user_agent="test", resolver=resolver, max_bytes=max_bytes)


def home_only(robots: httpx.Response) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return robots
        return httpx.Response(200, headers=HTML, text="<p>Головна</p>")

    return handle


async def test_reads_the_home_page_and_the_best_two_pages(reader: SiteReader) -> None:
    site = await reader.read("https://auditplus.com.ua/")
    assert site.key == "auditplus.com.ua"
    assert [page.url for page in site.pages] == [
        "https://auditplus.com.ua/",
        "https://auditplus.com.ua/vakansii",
        "https://auditplus.com.ua/pro-nas",
    ]


async def test_robots_txt_that_disallows_stops_the_read(reader: SiteReader) -> None:
    with pytest.raises(SiteError, match=r"robots\.txt") as caught:
        await reader.read("https://robots-closed.com.ua/")
    assert caught.value.kind == "robots"


@pytest.mark.parametrize(
    ("robots", "refusal"),
    [
        (httpx.Response(404), None),
        (httpx.Response(403), None),
        (httpx.Response(200, text="User-agent: other\nDisallow: /\n"), None),
        (httpx.Response(200, text="User-agent: lead-radar\nDisallow: /\n"), "robots"),
        (httpx.Response(429), "unreachable"),
        (httpx.Response(503), "unreachable"),
    ],
)
async def test_robots_txt_is_read_as_rfc_9309_says(
    robots: httpx.Response, refusal: str | None
) -> None:
    reader = reader_for(home_only(robots))
    if refusal is None:
        assert (await reader.read("https://firm.ua/")).pages
    else:
        with pytest.raises(SiteError) as caught:
            await reader.read("https://firm.ua/")
        assert caught.value.kind == refusal


async def test_a_private_address_is_never_contacted() -> None:
    contacted: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        contacted.append(str(request.url))
        return httpx.Response(200, headers=HTML, text="<p>x</p>")

    async def private(host: str) -> list[str]:
        return ["93.184.215.14", "10.0.0.5"] if host == "firm.ua" else ["93.184.215.14"]

    with pytest.raises(SiteError, match="non-public address") as caught:
        await reader_for(handle, resolver=private).read("https://firm.ua/")
    assert caught.value.kind == "blocked"
    assert contacted == []


async def test_a_redirect_to_a_private_address_is_blocked() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.host == "firm.ua" and request.url.path == "/":
            return httpx.Response(302, headers={"location": "http://intranet.firm.ua/"})
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, headers=HTML, text="<p>secret</p>")

    async def resolve(host: str) -> list[str]:
        return ["127.0.0.1"] if host == "intranet.firm.ua" else ["93.184.215.14"]

    with pytest.raises(SiteError) as caught:
        await reader_for(handle, resolver=resolve).read("https://firm.ua/")
    assert caught.value.kind == "blocked"


async def test_a_redirect_loop_gives_up() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(301, headers={"location": request.url.path + "x"})

    with pytest.raises(SiteError, match="redirects") as caught:
        await reader_for(handle).read("https://firm.ua/")
    assert caught.value.kind == "unreachable"


async def test_a_redirect_outside_the_web_is_blocked() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(302, headers={"location": "file:///etc/passwd"})

    with pytest.raises(SiteError, match="outside the web"):
        await reader_for(handle).read("https://firm.ua/")


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (httpx.Response(500, headers=HTML, text="oops"), "unreachable"),
        (
            httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF"),
            "not_html",
        ),
    ],
)
async def test_a_home_page_that_is_not_a_page(response: httpx.Response, kind: str) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404) if request.url.path == "/robots.txt" else response

    with pytest.raises(SiteError) as caught:
        await reader_for(handle).read("https://firm.ua/")
    assert caught.value.kind == kind


async def test_network_errors_and_dns_failures_are_unreachable() -> None:
    schemes: list[str] = []

    def refuse(request: httpx.Request) -> httpx.Response:
        schemes.append(request.url.scheme)
        raise httpx.ConnectError("[Errno 111] Connection refused", request=request)

    with pytest.raises(
        SiteError, match=r"https://firm\.ua/robots\.txt: ConnectError: \[Errno 111\] Connection"
    ) as caught:
        await reader_for(refuse).read("https://firm.ua/")
    assert caught.value.kind == "unreachable"
    assert schemes == ["https", "http"]  # one try over plain http, then the https error stands

    resolver = fixture_resolver(SITES_DIR)
    with pytest.raises(SiteError, match="DNS lookup failed"):
        await resolver("no-such-site.ua")


async def test_a_site_https_cannot_reach_is_read_over_http() -> None:
    def broken_tls(request: httpx.Request) -> httpx.Response:
        if request.url.scheme == "https":
            raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] expired", request=request)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, headers=HTML, text="<p>Головна</p>")

    site = await reader_for(broken_tls).read("https://firm.ua/")
    assert (site.url, site.key) == ("http://firm.ua/", "firm.ua")


async def test_only_a_failed_connection_is_retried_over_http() -> None:
    schemes: list[str] = []

    def unavailable(request: httpx.Request) -> httpx.Response:
        schemes.append(request.url.scheme)
        return httpx.Response(503)

    with pytest.raises(SiteError, match=r"robots\.txt answered HTTP 503"):
        await reader_for(unavailable).read("https://firm.ua/")
    assert schemes == ["https"]

    lookups: list[str] = []

    async def unknown(host: str) -> list[str]:
        lookups.append(host)
        raise SiteError("unreachable", f"{host}: DNS lookup failed (Name or service not known)")

    with pytest.raises(SiteError, match="DNS lookup failed"):
        await reader_for(unavailable, resolver=unknown).read("https://firm.ua/")
    assert lookups == ["firm.ua"]


async def test_a_page_is_cut_at_the_size_limit() -> None:
    big = "<p>" + "документ " * 50_000 + "</p>"

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, headers=HTML, text=big)

    reader = reader_for(handle, max_bytes=20_000)
    html = (await reader.read("https://firm.ua/")).pages[0].html
    # the last letter may be cut in half and decode as a replacement mark
    assert len(html) < len(big)
    assert len(html[:-1].encode()) <= 20_000
    assert big.startswith(html[:-1])


async def test_a_failing_extra_page_is_left_out() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /pro-nas\n")
        if request.url.path == "/vakansii":
            return httpx.Response(500)
        return httpx.Response(
            200, headers=HTML, text='<a href="/vakansii">Вакансії</a><a href="/pro-nas">Про нас</a>'
        )

    site = await reader_for(handle).read("https://firm.ua/")
    assert [page.url for page in site.pages] == ["https://firm.ua/"]


async def test_saved_sites_cannot_be_escaped(tmp_path: Path) -> None:
    root = tmp_path / "sites"
    (root / "firm.ua").mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    resolve = fixture_resolver(root)
    for host in ("..", "../outside"):
        with pytest.raises(SiteError, match="not a saved site"):
            await resolve(host)
    async with httpx.AsyncClient(transport=fixture_transport(root)) as http:
        assert (await http.get("https://firm.ua/missing")).status_code == 404


async def test_a_site_is_asked_for_its_version_in_the_languages_given_in_order() -> None:
    # Some sites pick a language version per request when the browser does not say; one such
    # site answered in Ukrainian on two runs and in Russian on the third.
    asked: list[str | None] = []

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(request.headers.get("accept-language"))
        return home_only(httpx.Response(404))(request)

    await reader_for(handle).read("https://firm.ua/", languages=("uk", "ru", "en"))
    assert len(asked) == 2  # robots.txt and the home page
    assert set(asked) == {"uk, ru;q=0.9, en;q=0.8"}
    asked.clear()
    await reader_for(handle).read("https://firm.ua/")
    assert asked == [None, None]
