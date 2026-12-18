"""The quote check. Pure: no I/O.

A reason of the model stays only if its quote has MIN_EVIDENCE_WORDS words or more and is on a
page the model saw. The quote is looked for with case, quote marks, dashes and spacing folded;
when that finds nothing, by its letters and digits alone, with letters that look alike folded,
from the start of a word on the page to the end of one. So another space or mark between the
words, a list's bullets, or a Latin letter for a Cyrillic one does not drop a quote. A kept quote
is stored as the site words it, and linked to the page, opened at it. A dropped reason says why:
its quote is too short, not on the site, or the quote of an earlier reason again.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote as percent_encode

from lead_radar.contracts import ModelPain, PageText, Pain, Unbacked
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
# Characters that look alike or vanish on screen, folded for the looser comparison: Latin
# letters that look like Cyrillic ones (after casefolding), other dashes and quote marks, "ё"
# (often written "е") and invisible marks.
_LOOK_ALIKE = str.maketrans(
    {
        "a": "а", "b": "в", "c": "с", "e": "е", "h": "н", "i": "і", "k": "к", "m": "м",
        "o": "о", "p": "р", "t": "т", "x": "х", "y": "у", "\u00ef": "ї", "\u00eb": "е",
        "ё": "е",
        "\u2010": "-", "\u2012": "-", "\u2015": "-", "\u2212": "-",
        "\u2039": "'", "\u203a": "'", "\u201a": "'", "\u201b": "'", "\u2032": "'",
        "\u02b9": "'", "\u2033": '"', "\u2026": "...",
        "\u00ad": None, "\u200b": None, "\u200c": None, "\u200d": None, "\u2060": None,
        "\ufeff": None,
    }
)  # fmt: skip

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
class FoldedPage:
    """A page's normalized text folded for a looser comparison, with the index in the page's
    own text of each of its characters."""

    page: CheckedPage
    text: str
    offsets: tuple[int, ...]

    @classmethod
    def of(cls, page: CheckedPage, *, letters_only: bool = False) -> FoldedPage:
        text, offsets = _fold_with_offsets(page.normalized, page.offsets, letters_only)
        return cls(page, text, offsets)

    def wording(self, start: int, end: int) -> str:
        """The page's own text for text[start:end]."""
        return collapse(self.page.text[self.offsets[start] : self.offsets[end - 1] + 1])

    def on_word_edges(self, start: int, end: int) -> bool:
        """Whether text[start:end] starts where a word of the page's own text starts and ends
        where one ends."""
        text = self.page.text
        before, after = self.offsets[start] - 1, self.offsets[end - 1] + 1
        starts = before < 0 or not text[before].isalnum()
        ends = after >= len(text) or not text[after].isalnum()
        return starts and ends


@dataclass(frozen=True, slots=True)
class QuoteCheck:
    """One reason as the quote check found it: kept, with the quote in the site's own wording and
    a link to it, or dropped with the problem."""

    reason: ModelPain
    kept: Pain | None
    problem: DropProblem | None
    on_page: bool  # whether the quote is on a page, whatever its problem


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


def _fold_with_offsets(
    text: str, origins: Sequence[int], letters_only: bool
) -> tuple[str, tuple[int, ...]]:
    chars: list[str] = []
    offsets: list[int] = []
    for char, origin in zip(text, origins, strict=True):
        for folded in char.translate(_LOOK_ALIKE):
            if letters_only and not folded.isalnum():
                continue
            if folded == " " and (not chars or chars[-1] == " "):
                continue  # a removed invisible mark leaves no double space
            chars.append(folded)
            offsets.append(origin)
    while chars and chars[-1] == " ":
        chars.pop()
        offsets.pop()
    return "".join(chars), tuple(offsets)


def fold(text: str, *, letters_only: bool = False) -> str:
    """Normalized text with look-alike characters folded; with letters_only, its letters and
    digits alone."""
    return _fold_with_offsets(text, range(len(text)), letters_only)[0]


class _Finder:
    """Finds quotes on the pages the model saw: as normalized, then by letters and digits."""

    def __init__(self, texts: Sequence[PageText]) -> None:
        self._pages = checked_pages(texts)
        self._letters: list[FoldedPage] | None = None  # folded when first needed

    def find(self, quote: str) -> tuple[str, str] | None:
        """The page that holds the quote, and the quote in the site's own wording."""
        for page in self._pages:
            start = page.normalized.find(quote)
            if start >= 0:
                first, last = page.offsets[start], page.offsets[start + len(quote) - 1]
                return page.url, collapse(page.text[first : last + 1])
        needle = fold(quote, letters_only=True)
        if not needle:
            return None
        if self._letters is None:
            self._letters = [FoldedPage.of(page, letters_only=True) for page in self._pages]
        for letters in self._letters:
            start = letters.text.find(needle)
            while start >= 0:
                end = start + len(needle)
                if letters.on_word_edges(start, end):
                    return letters.page.url, letters.wording(start, end)
                start = letters.text.find(needle, start + 1)
        return None


def check_quotes(pains: Sequence[ModelPain], texts: Sequence[PageText]) -> list[QuoteCheck]:
    """Each reason, in order, kept when its quote is on one of the pages the model saw.

    A quote must have MIN_EVIDENCE_WORDS words, be on a page, and not repeat the quote of a reason
    kept before it. A kept reason carries the quote as the site words it, since a model may
    change the case, the apostrophes or the marks between words, and a link that opens the page
    at the quote.
    """
    finder = _Finder(texts)
    checks: list[QuoteCheck] = []
    seen: set[str] = set()
    for pain in pains:
        quote = quote_as_checked(pain.evidence)
        found = finder.find(quote) if quote else None
        if len(quote.split()) < MIN_EVIDENCE_WORDS:
            checks.append(QuoteCheck(pain, None, "too short", found is not None))
        elif found is None:
            checks.append(QuoteCheck(pain, None, "not on the site", False))
        elif (same := fold(quote, letters_only=True)) in seen:
            checks.append(QuoteCheck(pain, None, "repeated", True))
        else:
            seen.add(same)
            checks.append(QuoteCheck(pain, _kept(pain, *found), None, True))
    return checks


def _kept(pain: ModelPain, page_url: str, wording: str) -> Pain:
    return Pain(
        text=pain.pain.strip(),
        evidence=wording,
        page_url=page_url,
        link=quote_link(page_url, wording),
    )


def ground_pains(
    pains: Sequence[ModelPain], texts: Sequence[PageText]
) -> tuple[list[Pain], Unbacked]:
    """The reasons whose quote is on one of the pages the model saw, and the ones left out, by
    why."""
    checks = check_quotes(pains, texts)
    kept = [check.kept for check in checks if check.kept is not None]
    return kept, unbacked_of(check.problem for check in checks)


def unbacked_of(problems: Iterable[DropProblem | None]) -> Unbacked:
    counts = Counter(problem for problem in problems if problem is not None)
    return Unbacked(
        too_short=counts["too short"],
        not_on_site=counts["not on the site"],
        repeated=counts["repeated"],
    )


def describe_unbacked(unbacked: Unbacked) -> list[str]:
    """The reasons left out, by why, in words: "2 quote(s) under 4 words"."""
    parts = [
        (unbacked.too_short, f"quote(s) under {MIN_EVIDENCE_WORDS} words"),
        (unbacked.not_on_site, "quote(s) not on the site"),
        (unbacked.repeated, "quote(s) repeated"),
    ]
    return [f"{count} {words}" for count, words in parts if count]


def unbacked_flag(unbacked: Unbacked) -> str | None:
    """An answer's reasons left out, as a flag on its result; None when it kept them all."""
    if not unbacked.total:
        return None
    return f"{unbacked.total} reason(s) dropped: {', '.join(describe_unbacked(unbacked))}"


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
