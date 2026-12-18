"""The quote check. Pure: no I/O.

A reason of the model stays only if its quote is on a page the model saw, word for word, with
case, quote marks, dashes and spacing folded. A kept quote is linked to the page, opened at it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote as percent_encode

from lead_radar.contracts import ModelPain, PageText, Pain
from lead_radar.signals import collapse

MIN_EVIDENCE_WORDS = 4
LINK_WORDS = 4  # a longer quote is linked by its first and last words, to keep the link short
# Typographic variants a model may "fix" when it copies a quote.
_QUOTE_FORMS = str.maketrans(
    {
        "\u2019": "'", "\u02bc": "'", "\u2018": "'", "`": "'", "\u00b4": "'",
        "\u00ab": '"', "\u00bb": '"', "\u201c": '"', "\u201d": '"', "\u201e": '"',
        "\u2013": "-", "\u2014": "-", "\u2011": "-", "\u00a0": " ",
    }
)  # fmt: skip
_QUOTE_EDGES = " .,;:!?\"'\u2026"

DropProblem = Literal["too short", "not on the site", "repeated"]


def normalize_quote(text: str) -> str:
    return collapse(text.translate(_QUOTE_FORMS).casefold())


def quote_as_checked(evidence: str) -> str:
    """A quote the way the check compares it: normalized, without the punctuation at its ends."""
    return normalize_quote(evidence).strip(_QUOTE_EDGES)


@dataclass(frozen=True, slots=True)
class CheckedPage:
    """A page the model saw, with its text normalized the way quotes are."""

    url: str
    text: str
    normalized: str
    offsets: tuple[int, ...]  # for each character of normalized, its index in text


@dataclass(frozen=True, slots=True)
class QuoteCheck:
    """One reason as the quote check found it: kept, with the quote in the site's own wording and
    a link to it, or dropped with the problem."""

    reason: ModelPain
    kept: Pain | None
    problem: DropProblem | None


def checked_pages(texts: Sequence[PageText]) -> list[CheckedPage]:
    return [CheckedPage(text.url, text.text, *_normalize_with_offsets(text.text)) for text in texts]


def _normalize_with_offsets(text: str) -> tuple[str, tuple[int, ...]]:
    """normalize_quote(text), with the index in text that each of its characters came from."""
    chars: list[str] = []
    offsets: list[int] = []
    gap = False
    for index, char in enumerate(text):
        if char.isspace():
            gap = bool(chars)
            continue
        if gap:
            chars.append(" ")
            offsets.append(index)
            gap = False
        for folded in char.translate(_QUOTE_FORMS).casefold():
            chars.append(folded)
            offsets.append(index)
    return "".join(chars), tuple(offsets)


def _find_quote(quote: str, pages: Sequence[CheckedPage]) -> tuple[str, str] | None:
    """The page that holds the quote, and the quote in the site's own wording."""
    for page in pages:
        start = page.normalized.find(quote)
        if start >= 0:
            first, last = page.offsets[start], page.offsets[start + len(quote) - 1]
            return page.url, collapse(page.text[first : last + 1])
    return None


def check_quotes(pains: Sequence[ModelPain], texts: Sequence[PageText]) -> list[QuoteCheck]:
    """Each reason, in order, kept when its quote is on one of the pages the model saw.

    A quote must have MIN_EVIDENCE_WORDS words, be on a page, and not repeat the quote of a reason
    kept before it. A kept reason carries the quote as the site words it, since a model may
    change the case or the apostrophes, and a link that opens the page at the quote.
    """
    pages = checked_pages(texts)
    checks: list[QuoteCheck] = []
    seen: set[str] = set()
    for pain in pains:
        quote = quote_as_checked(pain.evidence)
        found = _find_quote(quote, pages) if quote else None
        if len(quote.split()) < MIN_EVIDENCE_WORDS:
            checks.append(QuoteCheck(pain, None, "too short"))
        elif found is None:
            checks.append(QuoteCheck(pain, None, "not on the site"))
        elif quote in seen:
            checks.append(QuoteCheck(pain, None, "repeated"))
        else:
            seen.add(quote)
            page_url, wording = found
            kept = Pain(
                text=pain.pain.strip(),
                evidence=wording,
                page_url=page_url,
                link=quote_link(page_url, wording),
            )
            checks.append(QuoteCheck(pain, kept, None))
    return checks


def ground_pains(pains: Sequence[ModelPain], texts: Sequence[PageText]) -> tuple[list[Pain], int]:
    """The reasons whose quote is on one of the pages the model saw, and how many were dropped."""
    checks = check_quotes(pains, texts)
    kept = [check.kept for check in checks if check.kept is not None]
    return kept, len(checks) - len(kept)


def quote_link(page_url: str, wording: str) -> str:
    """The page, opened at the quote: browsers with text fragments scroll to it and highlight it.

    A longer quote is named by its first and last words, which highlights all of it.
    """
    words = wording.split()
    if len(words) > 2 * LINK_WORDS:
        directive = f"{_fragment(words[:LINK_WORDS])},{_fragment(words[-LINK_WORDS:])}"
    else:
        directive = _fragment(words)
    return f"{page_url.split('#', 1)[0]}#:~:text={directive}"


def _fragment(words: Sequence[str]) -> str:
    # "-", "," and "&" separate the parts of a text fragment, so they are escaped as well.
    return percent_encode(" ".join(words), safe="").replace("-", "%2D")
