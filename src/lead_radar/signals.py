"""What a firm's website shows, read from its HTML by code. No I/O: pages in, text and signals out.

Each page is parsed once into a PageView; the text the model reads, the links worth following and
the signals all come from that view.
"""

from __future__ import annotations

import codecs
import re
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from lead_radar.contracts import Page, PageText, Signals

# Characters of visible text per page that the model sees; quotes are checked against the same text.
TEXT_LIMIT_PER_PAGE = 3500
TITLE_LIMIT = 160
MAX_CONTACTS = 3

_INVISIBLE = ("script", "style", "noscript", "template", "svg", "iframe", "head")
# Block elements end a line, so a heading does not run into the paragraph after it.
_BLOCKS = (
    "p", "div", "section", "article", "header", "footer", "nav", "main", "aside", "li", "ul",
    "ol", "tr", "table", "form", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "br",
)  # fmt: skip
_WHITESPACE = re.compile(r"\s+")
_SPACES = re.compile(r"[^\S\n]+")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}")
_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?([A-Za-z0-9_-]+)""", re.IGNORECASE)
_HEADER_CHARSET = re.compile(r"charset\s*=\s*[\"']?([A-Za-z0-9_-]+)", re.IGNORECASE)
# Hosts where many firms each have a page, so the path names the firm: how many leading path
# segments do. A Kyiv notary's website on the map was sites.google.com/view/<site>.
_SHARED_HOSTS = {
    "sites.google.com": 2,
    "facebook.com": 1,
    "instagram.com": 1,
    "linktr.ee": 1,
    "t.me": 1,
}
# The tags qualify.build_messages wraps website text in; "<" becomes "‹" so a page can't fake them.
_PROMPT_DELIMITER = re.compile(r"<(/?)(page|website)\b", re.IGNORECASE)
_SKIPPED_FILES = (
    ".pdf",
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".zip",
)

# Role mailboxes only. A personal address is never kept: a way to reach the firm is enough.
GENERIC_MAILBOXES = frozenset(
    {
        "info", "office", "contact", "contacts", "hello", "mail", "post", "admin", "sales",
        "support", "help", "reception", "secretary", "buh", "accounting", "kancelaria", "biuro",
        "kontakt", "service", "team", "hr", "jobs", "career", "careers", "law", "legal", "tax",
        "audit", "insurance", "logistics", "cargo", "booking", "zapyt", "zakaz", "order",
    }
)  # fmt: skip

CAREERS_WORDS = (
    "career", "jobs", "vacanc", "вакансі", "кар'єр", "кар’єр", "карʼєр", "kariera", "praca",
    "karriere", "stellenangebot", "join-us", "join us", "робота у нас", "work with us",
)  # fmt: skip
ABOUT_WORDS = (
    "about", "o-nas", "pro-nas", "про нас", "про-нас", "про компанію", "company", "team",
    "команда", "komanda", "o firmie", "ueber-uns", "über uns",
)  # fmt: skip
SERVICES_WORDS = (
    "services",
    "poslug",
    "posluh",
    "uslug",
    "послуг",
    "usług",
    "leistungen",
    "practice",
    "практик",
)
CONTACT_WORDS = ("contact", "kontakt", "контакт")
# "кабінет" alone also means an office room, so only the phrases that mean a client area count.
PORTAL_WORDS = (
    "кабінет клієнта", "особистий кабінет", "client portal", "customer portal", "client login",
    "strefa klienta", "portal klienta", "kundenportal", "mandantenportal",
)  # fmt: skip
CHAT_WIDGET_MARKERS = (
    "jivosite", "jivo.chat", "code.jivo", "tawk.to", "binotel", "crisp.chat", "widget.intercom",
    "helpcrunch", "chatra", "livechatinc", "tidio", "bitrix24", "ringostat", "kommo",
)  # fmt: skip
# Pages worth reading after the home page, best first: hiring says "now", the rest says "who".
_LINK_PRIORITY = (CAREERS_WORDS, ABOUT_WORDS, SERVICES_WORDS, CONTACT_WORDS)


@dataclass(frozen=True, slots=True)
class Link:
    url: str
    text: str  # casefolded anchor text


@dataclass(frozen=True, slots=True)
class PageView:
    url: str
    text: str  # all visible text: one line per block, spaces collapsed
    links: tuple[Link, ...]
    mailto: tuple[str, ...]
    tel: tuple[str, ...]
    language: str | None
    title: str | None
    has_contact_form: bool
    has_chat_widget: bool
    has_english_link: bool


def collapse(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip()


def decode_html(body: bytes, content_type: str | None) -> str:
    """Bytes to text: the header's charset, else the page's meta charset, else UTF-8."""
    for found in (_charset_from_header(content_type), _charset_from_meta(body)):
        if found is not None:
            return body.decode(found, errors="replace")
    return body.decode("utf-8", errors="replace")


def _charset_from_header(content_type: str | None) -> str | None:
    match = _HEADER_CHARSET.search(content_type or "")
    return _known_codec(match.group(1)) if match else None


def _charset_from_meta(body: bytes) -> str | None:
    match = _META_CHARSET.search(body[:4096])
    return _known_codec(match.group(1).decode("ascii")) if match else None


def _known_codec(name: str) -> str | None:
    try:
        return codecs.lookup(name).name
    except LookupError:
        return None


def parse_page(page: Page) -> PageView:
    soup = BeautifulSoup(page.html, "html.parser")
    links, mailto, tel = _read_anchors(soup, page.url)
    title_tag = soup.find("title")
    title = collapse(title_tag.get_text())[:TITLE_LIMIT] if isinstance(title_tag, Tag) else ""
    has_english_link = any(
        _attr(tag, "hreflang").lower().startswith("en") for tag in soup.find_all(["a", "link"])
    ) or any(_is_english_link(link) for link in links)
    language = _language(soup)
    has_contact_form = any(_is_contact_form(form) for form in _tags(soup, "form"))
    # Widgets are scripts, which the visible text drops, so look at the raw HTML.
    has_chat_widget = any(marker in page.html.lower() for marker in CHAT_WIDGET_MARKERS)
    return PageView(
        url=page.url,
        text=_visible_text(soup),
        links=tuple(links),
        mailto=tuple(mailto),
        tel=tuple(tel),
        language=language,
        title=title or None,
        has_contact_form=has_contact_form,
        has_chat_widget=has_chat_widget,
        has_english_link=has_english_link,
    )


def _visible_text(soup: BeautifulSoup) -> str:
    for tag in soup(_INVISIBLE):
        tag.decompose()
    # Text a visitor cannot see is where injected instructions hide. CSS classes in external
    # stylesheets are not evaluated, so this removes only what the markup itself hides.
    for tag in [tag for tag in _tags(soup, "*") if _is_hidden(tag)]:
        if not tag.decomposed:
            tag.decompose()
    for tag in soup(_BLOCKS):
        tag.insert_before("\n")
        tag.insert_after("\n")
    lines = (_SPACES.sub(" ", line).strip() for line in soup.get_text("").splitlines())
    return "\n".join(line for line in lines if line)


def _is_hidden(tag: Tag) -> bool:
    style = _attr(tag, "style").replace(" ", "").lower()
    return (
        tag.has_attr("hidden")
        or _attr(tag, "aria-hidden").lower() == "true"
        or "display:none" in style
        or "visibility:hidden" in style
    )


def _tags(soup: BeautifulSoup | Tag, name: str) -> list[Tag]:
    return [tag for tag in soup.find_all(True if name == "*" else name) if isinstance(tag, Tag)]


def _attr(tag: object, name: str) -> str:
    if not isinstance(tag, Tag):
        return ""
    value = tag.get(name)
    if isinstance(value, list):
        return " ".join(value)
    return value or ""


def _read_anchors(soup: BeautifulSoup, base_url: str) -> tuple[list[Link], list[str], list[str]]:
    links: list[Link] = []
    mailto: list[str] = []
    tel: list[str] = []
    for anchor in _tags(soup, "a"):
        href = _attr(anchor, "href").strip()
        lowered = href.lower()
        if lowered.startswith("mailto:"):
            mailto.append(href[len("mailto:") :].split("?")[0])
        elif lowered.startswith("tel:"):
            tel.append(href[len("tel:") :])
        elif href and not lowered.startswith(("javascript:", "#")):
            links.append(Link(urljoin(base_url, href), collapse(anchor.get_text(" ")).casefold()))
    return links, mailto, tel


def _language(soup: BeautifulSoup) -> str | None:
    primary = _attr(soup.find("html"), "lang").split("-")[0].split("_")[0].strip().lower()
    return primary if re.fullmatch(r"[a-z]{2}", primary) else None


def _is_contact_form(form: Tag) -> bool:
    if _attr(form, "role") == "search":
        return False
    if form.find("textarea") is not None:
        return True
    return any(_attr(field, "type").lower() in {"email", "tel"} for field in _tags(form, "input"))


def _is_english_link(link: Link) -> bool:
    path = urlsplit(link.url).path.lower()
    return link.text in {"en", "eng", "english"} or path == "/en" or path.startswith("/en/")


def page_text(view: PageView, limit: int = TEXT_LIMIT_PER_PAGE) -> PageText:
    """The page as the model sees it. A page cannot open or close the prompt's own blocks."""
    text = _PROMPT_DELIMITER.sub(lambda match: "‹" + match.group(1) + match.group(2), view.text)
    if len(text) > limit:
        cut = text[:limit]
        boundary = max(cut.rfind(" "), cut.rfind("\n"))
        text = cut[:boundary] if boundary > 0 else cut
    return PageText(url=view.url, text=text)


def site_key(url: str) -> str:
    """Whose website this is: the host without "www.", and on a host that many firms share, the
    path that names the firm too (sites.google.com/view/<site>, facebook.com/<page>).

    The key decides which firms count as the same one: a recheck, the do-not-contact list and
    the Airtable row all go by it.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".").removeprefix("www.")
    if host.endswith(".facebook.com"):  # m., web., business. and the language subdomains
        host = "facebook.com"
    depth = _SHARED_HOSTS.get(host)
    if depth is None:
        return host
    segments = [segment for segment in parts.path.lower().split("/") if segment][:depth]
    if segments == ["profile.php"]:  # a Facebook page without a name: its id is in the query
        page_id = parse_qs(parts.query).get("id", [""])[0]
        if page_id:
            segments = [f"profile.php?id={page_id}"]
    return "/".join([host, *segments])


def pick_extra_pages(home: PageView, key: str, limit: int) -> list[str]:
    """Same-site pages worth reading after the home page, best first, at most `limit`."""
    if limit <= 0:
        return []
    home_url = home.url.split("#")[0].rstrip("/")
    candidates: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    for position, link in enumerate(home.links):
        url = link.url.split("#")[0]
        if url.rstrip("/") == home_url or url in seen or not _is_same_site_page(url, key):
            continue
        rank = _link_rank(link)
        if rank is not None:
            seen.add(url)
            candidates.append((rank, position, url))
    candidates.sort()
    return [url for _, _, url in candidates[:limit]]


def _is_same_site_page(url: str, key: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or site_key(url) != key:
        return False
    return not parts.path.lower().endswith(_SKIPPED_FILES)


def _link_rank(link: Link) -> int | None:
    haystack = f"{urlsplit(link.url).path.lower()} {link.text}"
    for rank, words in enumerate(_LINK_PRIORITY):
        if any(word in haystack for word in words):
            return rank
    return None


def is_generic_mailbox(address: str) -> bool:
    local = address.split("@", 1)[0].lower()
    return local.rstrip("0123456789").rstrip("._-") in GENERIC_MAILBOXES


def _normalize_phone(raw: str) -> str | None:
    digits = re.sub(r"[^\d+]", "", raw)
    plain = digits.lstrip("+")
    if not plain.isdigit() or not 9 <= len(plain) <= 15:
        return None
    return digits if digits.startswith("+") else plain


def read_signals(views: Sequence[PageView]) -> Signals:
    if not views:
        raise ValueError("read_signals needs at least the home page")
    home = views[0]
    emails: list[str] = []
    phones: list[str] = []
    for view in views:
        for address in (*view.mailto, *_EMAIL.findall(view.text)):
            if is_generic_mailbox(address) and address.lower() not in emails:
                emails.append(address.lower())
        for raw in view.tel:
            phone = _normalize_phone(raw)
            if phone is not None and phone not in phones:
                phones.append(phone)
    all_links = [link for view in views for link in view.links]
    texts = " ".join(view.text.casefold() for view in views)
    return Signals(
        pages_read=len(views),
        language=home.language,
        title=home.title,
        generic_emails=tuple(emails[:MAX_CONTACTS]),
        phones=tuple(phones[:MAX_CONTACTS]),
        has_contact_form=any(view.has_contact_form for view in views),
        has_client_portal=any(word in texts for word in PORTAL_WORDS)
        or any(any(word in link.text for word in PORTAL_WORDS) for link in all_links),
        has_careers_page=any(_link_rank(link) == 0 for link in all_links)
        or any(_link_rank(Link(view.url, "")) == 0 for view in views[1:]),
        has_chat_widget=any(view.has_chat_widget for view in views),
        has_english_version=any(view.has_english_link for view in views),
    )
