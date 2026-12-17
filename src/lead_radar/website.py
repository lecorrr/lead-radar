"""Reads a firm's website: robots.txt first, then the home page and up to two more pages of the
same site.

Website addresses come from open map data that anyone can edit, so only public addresses are
contacted: each host is resolved and checked before every request, redirects included. Pages are
cut at a size limit, and every request has a timeout. A site is asked for its version in the
profile's languages, as a browser would; without that, some sites change language between
visits. Also two stand-ins for the internet: the saved websites that tests, evals and offline
demos read, and SavedSites, which serves the pages a run kept for a firm.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from lead_radar.contracts import Page, Site, SiteError, Snapshot, describe_error
from lead_radar.signals import decode_html, parse_page, pick_extra_pages, site_key

log = logging.getLogger(__name__)

Resolver = Callable[[str], Awaitable[list[str]]]

MAX_REDIRECTS = 4
ROBOTS_MAX_BYTES = 200_000
# The token robots.txt rules are matched against; the full User-Agent carries a contact link.
ROBOTS_AGENT = "lead-radar"
_REDIRECTS = {301, 302, 303, 307, 308}


@dataclass(frozen=True, slots=True)
class _Fetched:
    url: str
    status: int
    content_type: str
    location: str | None
    body: bytes


async def resolve_host(host: str) -> list[str]:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise SiteError("unreachable", f"{host}: DNS lookup failed ({error.strerror})") from error
    return sorted({str(info[4][0]) for info in infos})


class SiteReader:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        user_agent: str,
        resolver: Resolver = resolve_host,
        max_pages: int = 3,
        max_bytes: int = 1_500_000,
        timeout_s: float = 10.0,
    ) -> None:
        if max_pages < 1:
            raise ValueError("max_pages must be at least 1")
        self._http = http
        self._user_agent = user_agent
        self._resolver = resolver
        self._max_pages = max_pages
        self._max_bytes = max_bytes
        self._timeout = httpx.Timeout(timeout_s)

    async def read(self, url: str, *, languages: Sequence[str] = ()) -> Site:
        """The home page and up to two more pages, in the first of `languages` the site has.
        A site that https cannot connect to (no TLS, a broken certificate, nothing on port 443)
        gets one try over plain http."""
        headers = {"User-Agent": self._user_agent, "Accept": "text/html,text/plain;q=0.8"}
        if languages:
            headers["Accept-Language"] = accept_language(languages)
        try:
            return await self._read(url, headers)
        except SiteError as error:
            if not (url.startswith("https://") and isinstance(error.__cause__, httpx.ConnectError)):
                raise
            first = error
        log.info("https failed, trying http url=%s reason=%s", url, first)
        try:
            return await self._read("http://" + url.removeprefix("https://"), headers)
        except SiteError as second:
            if second.kind == "unreachable":
                raise first from first.__cause__  # http did not help: the https cause stands
            raise

    async def _read(self, url: str, headers: Mapping[str, str]) -> Site:
        rules = await self._robots(url, headers)
        if not rules.can_fetch(ROBOTS_AGENT, url):
            raise SiteError("robots", "the site's robots.txt asks robots not to read it")
        home = await self._get(url, self._max_bytes, headers)
        if _origin(home.url) != _origin(url):
            rules = await self._robots(home.url, headers)
            if not rules.can_fetch(ROBOTS_AGENT, home.url):
                raise SiteError("robots", "the site's robots.txt asks robots not to read it")
        if home.status != 200:
            raise SiteError("unreachable", f"the home page answered HTTP {home.status}")
        if not _is_html(home.content_type):
            raise SiteError("not_html", f"the home page is {home.content_type or 'not HTML'}")
        home_page = Page(home.url, decode_html(home.body, home.content_type))
        key = site_key(home.url)
        pages = [home_page]
        for extra_url in pick_extra_pages(parse_page(home_page), key, self._max_pages - 1):
            page = await self._optional_page(extra_url, rules, headers)
            if page is not None:
                pages.append(page)
        return Site(url=home.url, key=key, pages=tuple(pages))

    async def _optional_page(
        self, url: str, rules: RobotFileParser, headers: Mapping[str, str]
    ) -> Page | None:
        """A page after the home page; a missing or failing one is left out, not fatal."""
        if not rules.can_fetch(ROBOTS_AGENT, url):
            return None
        try:
            fetched = await self._get(url, self._max_bytes, headers)
        except SiteError as error:
            log.info("page skipped url=%s kind=%s reason=%s", url, error.kind, error)
            return None
        if fetched.status != 200 or not _is_html(fetched.content_type):
            log.info("page skipped url=%s status=%s", url, fetched.status)
            return None
        return Page(fetched.url, decode_html(fetched.body, fetched.content_type))

    async def _robots(self, url: str, headers: Mapping[str, str]) -> RobotFileParser:
        """Rules for the site, read as RFC 9309 says: a 4xx means there are no rules; a 5xx, a
        429 or no answer means the site must not be read, so it counts as unreachable."""
        robots_url = f"{_origin(url)}/robots.txt"
        fetched = await self._get(robots_url, ROBOTS_MAX_BYTES, headers)
        parser = RobotFileParser(robots_url)
        if fetched.status == 200:
            parser.parse(decode_html(fetched.body, fetched.content_type).splitlines())
        elif 400 <= fetched.status < 500 and fetched.status != 429:
            parser.parse([])  # no rules: everything may be read
        else:
            raise SiteError("unreachable", f"robots.txt answered HTTP {fetched.status}")
        return parser

    async def _get(self, url: str, max_bytes: int, headers: Mapping[str, str]) -> _Fetched:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            await self._require_public(current)
            fetched = await self._get_once(current, max_bytes, headers)
            if fetched.status not in _REDIRECTS or not fetched.location:
                return fetched
            current = urljoin(current, fetched.location)
            if urlsplit(current).scheme not in {"http", "https"}:
                raise SiteError("blocked", "a redirect pointed outside the web")
        raise SiteError("unreachable", f"more than {MAX_REDIRECTS} redirects")

    async def _require_public(self, url: str) -> None:
        host = urlsplit(url).hostname or ""
        addresses = await self._resolver(host)
        if not addresses:
            raise SiteError("unreachable", f"{host}: no address")
        for address in addresses:
            if not ipaddress.ip_address(address).is_global:
                raise SiteError("blocked", f"{host} resolves to a non-public address ({address})")

    async def _get_once(self, url: str, max_bytes: int, headers: Mapping[str, str]) -> _Fetched:
        body = bytearray()
        try:
            async with self._http.stream(
                "GET", url, headers=headers, timeout=self._timeout, follow_redirects=False
            ) as response:
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) >= max_bytes:
                        break
        except httpx.HTTPError as error:
            raise SiteError("unreachable", f"{url}: {describe_error(error)}") from error
        return _Fetched(
            url=str(response.url),
            status=response.status_code,
            content_type=response.headers.get("content-type", ""),
            location=response.headers.get("location"),
            body=bytes(body[:max_bytes]),
        )


def accept_language(languages: Sequence[str]) -> str:
    """An Accept-Language value that prefers the languages in order: ("uk", "ru", "en") gives
    "uk, ru;q=0.9, en;q=0.8"."""
    weighted = [
        language if rank == 0 else f"{language};q={max(10 - rank, 1) / 10:g}"
        for rank, language in enumerate(languages)
    ]
    return ", ".join(weighted)


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _is_html(content_type: str) -> bool:
    return "html" in content_type.lower()


# --- saved websites (tests, evals, offline demos) ---------------------------------------------

# Any public address: the saved sites are never contacted, but the address check still runs.
FIXTURE_ADDRESS = "93.184.215.14"


def fixture_transport(root: Path) -> httpx.MockTransport:
    """Serves <root>/<host>/: "/" is index.html, "/a/b" is a__b.html, robots.txt as is.

    A file "_status" in a host folder makes every request answer that HTTP status.
    """
    base = root.resolve()

    def handle(request: httpx.Request) -> httpx.Response:
        host_dir = (base / request.url.host).resolve()
        if host_dir.parent != base or not host_dir.is_dir():
            return httpx.Response(404)
        status_file = host_dir / "_status"
        if status_file.is_file():
            return httpx.Response(int(status_file.read_text(encoding="utf-8").strip()))
        name = _fixture_name(request.url.path)
        page = host_dir / name
        if not page.is_file():
            return httpx.Response(404, text="not found")
        content_type = "text/plain" if name.endswith(".txt") else "text/html; charset=utf-8"
        return httpx.Response(
            200, content=page.read_bytes(), headers={"content-type": content_type}
        )

    return httpx.MockTransport(handle)


def _fixture_name(path: str) -> str:
    trimmed = path.strip("/")
    if not trimmed:
        return "index.html"
    if trimmed == "robots.txt":
        return trimmed
    name = trimmed.replace("/", "__")
    return name if name.endswith(".html") else f"{name}.html"


def fixture_resolver(root: Path) -> Resolver:
    """Hosts with a folder in `root` resolve to a public address, or to the one in "_address"."""
    base = root.resolve()

    async def resolve(host: str) -> list[str]:
        host_dir = (base / host).resolve()
        if host_dir.parent != base or not host_dir.is_dir():
            raise SiteError("unreachable", f"{host}: DNS lookup failed (not a saved site)")
        pinned = host_dir / "_address"
        if pinned.is_file():
            return [pinned.read_text(encoding="utf-8").strip()]
        return [FIXTURE_ADDRESS]

    return resolve


class SavedSites:
    """The websites as a run read them, served again in place of the internet: a firm is judged
    again on exactly the pages its decision was made from."""

    def __init__(self, snapshots: Iterable[Snapshot]) -> None:
        self._sites = {snapshot.key: snapshot.site for snapshot in snapshots}

    async def read(self, url: str, *, languages: Sequence[str] = ()) -> Site:
        del languages  # the pages are in the language they were read in
        site = self._sites.get(site_key(url))
        if site is None:
            raise SiteError("unreachable", "no saved pages for this site")
        return site
