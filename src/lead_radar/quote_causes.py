"""Why a reason's quote is not on the site: the closest text on the pages the model saw, and the
likely cause. Pure: no I/O.

`lead-radar quotes` (quote_report.py) shows this for each reason a run dropped, so that a lesson
or a fix in code goes after the actual cause. A quote whose words are on a page in look-alike
characters, or with other spaces or marks between them, is kept by the check itself
(quotes.py). The causes of the rest are tried in this order:

- joined: the quote's words are on the pages, but in pieces from different places;
- words left out: every word of the quote is in one passage, which has more words between them;
- changed words: one passage is a near copy of the quote, with words changed, added or in
  another form;
- another language: the quote is in a language the pages are not in, or the closest text is on a
  page in another language and clearly closer than any text in the quote's: the model translated
  it;
- own words: no passage is a near copy; the model put the quote in its own words or made it up.

A quote's own language is tried before another: a page in Ukrainian may have a sentence in
English, and a quote of it with a word changed is changed words, not a translation.

How alike two texts are is measured character by character. On three full pages, the closest run
of words to an unrelated quote from another firm's site is 0.4 to 0.5 alike, and up to 0.81 for
a quote of four words; a near copy with a word ending changed in every five words is 0.88 or
more. So the likeness is shown, but below CLOSE_ALIKE it is not taken as a cause.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Literal

from lead_radar.contracts import PageText
from lead_radar.quotes import CheckedPage, FoldedPage, checked_pages, fold, quote_as_checked

Cause = Literal[
    "joined",
    "words left out",
    "changed words",
    "another language",
    "own words",
]

MIN_PIECE_WORDS = 2  # a single word is on most pages by chance
MAX_GAP_WORDS = 8  # pieces at most this many words apart on a page are one passage
JOINED_SHARE = 0.8  # pieces from different places must hold this share of the quote's words
CHANGED_SHARE = 0.5  # one passage must hold this share of them for "changed words"...
MIN_CHANGED_WORDS = 3  # ...and this many: two words of four are often on a page by chance
CLOSE_ALIKE = 0.85  # text this alike to the quote is the quote with some words changed
TRANSLATED_ALIKE = 0.4  # text in another language this alike may be the quote's original...
TRANSLATED_MARGIN = 0.1  # ...when it is this much more alike than any text in the quote's own
CHANGED = "a passage is close, with words changed or added"
OWN_WORDS = "no passage is a near copy: the model put it in its own words or made it up"

_UKRAINIAN_ONLY = frozenset("іїєґ")
_RUSSIAN_ONLY = frozenset("ыэъё")
_WORD = re.compile(r"\S+")


@dataclass(frozen=True, slots=True)
class Passage:
    """Text on a page the model saw, as the page words it."""

    page_url: str
    wording: str
    alike: float | None  # how alike to the quote, 0 to 1; None for a piece of a joined quote


@dataclass(frozen=True, slots=True)
class Explanation:
    cause: Cause
    detail: str
    passages: tuple[Passage, ...]  # the closest text, or the pieces of a joined quote


def explain(evidence: str, texts: Sequence[PageText]) -> Explanation:
    """Why the quote is not on any of the pages: the first cause that fits, with the text that
    shows it. For a quote the check dropped as not on the site."""
    quote = quote_as_checked(evidence)
    pages = checked_pages(texts)
    forms = [FoldedPage.of(page) for page in pages]
    folded_quote = fold(quote)
    pieced = _explain_by_pieces(folded_quote, forms)
    if pieced is not None:
        return pieced
    closest = [_closest(folded_quote, [form]) for form in forms]  # one per page
    best = max((each for each in closest if each is not None), key=_likeness, default=None)
    shown = () if best is None else (best,)
    if _likeness(best) >= CLOSE_ALIKE:
        return Explanation("changed words", CHANGED, shown)
    return _translated(quote, pages, closest) or Explanation("own words", OWN_WORDS, shown)


def _likeness(passage: Passage | None) -> float:
    return 0.0 if passage is None or passage.alike is None else passage.alike


def _alike(first: str, second: str) -> float:
    return SequenceMatcher(None, first, second, autojunk=False).ratio()


# --- the closest text -------------------------------------------------------------------------


def _closest(folded_quote: str, forms: Sequence[FoldedPage]) -> Passage | None:
    """The run of words on the pages most alike to the quote, character by character: the best
    window as long as the quote, then its ends moved a few words either way."""
    size = len(folded_quote.split())
    matcher = SequenceMatcher(None, autojunk=False)
    matcher.set_seq2(folded_quote)  # the matcher keeps what it learns about the quote
    best: tuple[float, FoldedPage, list[tuple[int, int]], int, int] | None = None
    for form in forms:
        spans = [match.span() for match in _WORD.finditer(form.text)]
        floor = best[0] if best is not None else 0.0
        window = _best_window(matcher, form.text, spans, min(size, len(spans)), floor)
        if window is not None:
            best = (window[0], form, spans, window[1], window[2])
    if best is None:
        return None
    alike, form, spans, first, end = best
    alike, first, end = _widen(matcher, form.text, spans, (alike, first, end))
    return Passage(form.page.url, form.wording(spans[first][0], spans[end - 1][1]), alike)


def _best_window(
    matcher: SequenceMatcher[str],
    text: str,
    spans: Sequence[tuple[int, int]],
    size: int,
    floor: float,
) -> tuple[float, int, int] | None:
    """The run of size words most alike to the quote, when more than floor: how alike, its
    first word and the word after its last."""
    best: tuple[float, int, int] | None = None
    for first in range(len(spans) - size + 1) if size else ():
        alike = _alike_at_least(matcher, text[spans[first][0] : spans[first + size - 1][1]], floor)
        if alike is not None:
            best, floor = (alike, first, first + size), alike
    return best


def _widen(
    matcher: SequenceMatcher[str],
    text: str,
    spans: Sequence[tuple[int, int]],
    window: tuple[float, int, int],
) -> tuple[float, int, int]:
    """The window with its start, then its end, moved up to MAX_GAP_WORDS words either way, if
    that is more alike: a quote with words left out or added matches a longer or shorter run."""
    best = window
    _, first, end = window
    for start in range(max(0, first - MAX_GAP_WORDS), min(end, first + MAX_GAP_WORDS + 1)):
        alike = _alike_at_least(matcher, text[spans[start][0] : spans[end - 1][1]], best[0])
        if alike is not None:
            best = (alike, start, end)
    first = best[1]
    last = min(len(spans), end + MAX_GAP_WORDS)
    for stop in range(max(first + 1, end - MAX_GAP_WORDS), last + 1):
        alike = _alike_at_least(matcher, text[spans[first][0] : spans[stop - 1][1]], best[0])
        if alike is not None:
            best = (alike, first, stop)
    return best


def _alike_at_least(matcher: SequenceMatcher[str], text: str, floor: float) -> float | None:
    """How alike text is to the matcher's quote, when more than floor; the cheap upper bounds
    rule most windows out first."""
    matcher.set_seq1(text)
    if matcher.real_quick_ratio() <= floor or matcher.quick_ratio() <= floor:
        return None
    alike = matcher.ratio()
    return alike if alike > floor else None


# --- the language -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Letters:
    cyrillic: int
    latin: int
    ukrainian: int  # letters only Ukrainian uses
    russian: int  # letters only Russian uses

    @classmethod
    def of(cls, text: str) -> _Letters:
        counts: Counter[str] = Counter()
        for char in text.casefold():
            if "\u0400" <= char <= "\u04ff":
                counts["cyrillic"] += 1
                counts["ukrainian"] += char in _UKRAINIAN_ONLY
                counts["russian"] += char in _RUSSIAN_ONLY
            elif char.isascii() and char.isalpha():
                counts["latin"] += 1
        return cls(counts["cyrillic"], counts["latin"], counts["ukrainian"], counts["russian"])

    def language(self) -> str | None:
        """The language of a short text, from the letters only it uses; None when they do not
        tell."""
        if self.latin > self.cyrillic:
            return "Latin letters" if self.latin >= 3 else None
        if self.ukrainian and not self.russian:
            return "Ukrainian"
        if self.russian and not self.ukrainian:
            return "Russian"
        return None

    def languages(self) -> set[str]:
        """The languages a page has more than a few words in. In running text about 7% of the
        letters are Ukrainian-only in Ukrainian and about 2% Russian-only in Russian."""
        found: set[str] = set()
        if self.ukrainian >= 3 and self.ukrainian >= 0.01 * self.cyrillic:
            found.add("Ukrainian")
        if self.russian >= 3 and self.russian >= 0.003 * self.cyrillic:
            found.add("Russian")
        if self.latin >= 20 and self.latin >= 0.2 * (self.latin + self.cyrillic):
            found.add("Latin letters")
        return found


def _translated(
    quote: str, pages: Sequence[CheckedPage], closest: Sequence[Passage | None]
) -> Explanation | None:
    """Another language: the quote's language is not the pages', or a page in another language
    has text clearly closer to the quote than any page in the quote's own. closest is the
    closest text on each page."""
    language = _Letters.of(quote).language()
    if language is None:
        return None
    languages = [_Letters.of(page.text).languages() for page in pages]
    site = set().union(*languages)
    if site and language not in site:
        best = max((each for each in closest if each is not None), key=_likeness, default=None)
        detail = f"the quote is in {language}, the pages in {' and '.join(sorted(site))}"
        return Explanation("another language", detail, () if best is None else (best,))
    pairs = list(zip(closest, languages, strict=True))
    own = max((_likeness(each) for each, found in pairs if language in found), default=0.0)
    others = [(each, found) for each, found in pairs if found and language not in found]
    if not others:
        return None
    passage, found = max(others, key=lambda pair: _likeness(pair[0]))
    alike = _likeness(passage)
    if passage is None or alike < TRANSLATED_ALIKE or alike < own + TRANSLATED_MARGIN:
        return None
    detail = f"the quote is in {language}, the closest text in {' and '.join(sorted(found))}"
    return Explanation("another language", detail, (passage,))


# --- pieces of the quote ---------------------------------------------------------------------


def _tokens(text: str) -> tuple[tuple[str, ...], tuple[tuple[int, int], ...]]:
    """The words of text by their letters and digits only, and where those are in text."""
    words: list[str] = []
    spans: list[tuple[int, int]] = []
    for match in _WORD.finditer(text):
        kept = [i for i, char in enumerate(match.group()) if char.isalnum()]
        if kept:
            words.append("".join(match.group()[i] for i in kept))
            spans.append((match.start() + kept[0], match.start() + kept[-1] + 1))
    return tuple(words), tuple(spans)


@dataclass(frozen=True, slots=True)
class _Words:
    """A page's words, with where each is in its folded text."""

    form: FoldedPage
    words: tuple[str, ...]
    spans: tuple[tuple[int, int], ...]

    @classmethod
    def of(cls, form: FoldedPage) -> _Words:
        return cls(form, *_tokens(form.text))

    def passage(self, first: int, end: int, folded_quote: str | None) -> Passage:
        start, stop = self.spans[first][0], self.spans[end - 1][1]
        alike = None if folded_quote is None else _alike(folded_quote, self.form.text[start:stop])
        return Passage(self.form.page.url, self.form.wording(start, stop), alike)


@dataclass(frozen=True, slots=True)
class _Piece:
    """Words start to end of the quote, found together at each of places (page, first word)."""

    start: int
    end: int
    places: tuple[tuple[int, int], ...]

    @property
    def size(self) -> int:
        return self.end - self.start


@dataclass(frozen=True, slots=True)
class _Group:
    """Pieces that follow one another on a page: the page, its first word and the word after
    its last."""

    pieces: tuple[_Piece, ...]
    page: int
    first: int
    end: int

    @property
    def held(self) -> int:
        return sum(piece.size for piece in self.pieces)


def _explain_by_pieces(folded_quote: str, forms: Sequence[FoldedPage]) -> Explanation | None:
    """Joined, words left out, or changed words, from the runs of the quote's words that the
    pages have; None when they do not settle it."""
    quote_words, _ = _tokens(folded_quote)
    if not quote_words:
        return None
    pages = [_Words.of(form) for form in forms]
    groups = _groups(_pieces(quote_words, pages))
    if not groups:
        return None
    if len(groups) >= 2 and sum(group.held for group in groups) >= JOINED_SHARE * len(quote_words):
        shown = tuple(pages[group.page].passage(group.first, group.end, None) for group in groups)
        return Explanation("joined", f"its pieces are in {len(groups)} places", shown)
    main = max(groups, key=lambda group: group.held)
    matched, first, end = _aligned(quote_words, pages[main.page], main)
    passage = pages[main.page].passage(first, end, folded_quote)
    if matched == len(quote_words):
        return Explanation("words left out", "the page has more words between them", (passage,))
    if matched >= max(MIN_CHANGED_WORDS, CHANGED_SHARE * len(quote_words)):
        return Explanation("changed words", CHANGED, (passage,))
    return None


def _aligned(quote_words: Sequence[str], page: _Words, group: _Group) -> tuple[int, int, int]:
    """How many of the quote's words, in order, the passage around the group has, a single word
    counting too; and that passage: its first word and the word after its last."""
    low = max(0, group.first - MAX_GAP_WORDS)
    high = min(len(page.words), group.end + MAX_GAP_WORDS)
    matcher = SequenceMatcher(None, quote_words, page.words[low:high], autojunk=False)
    blocks = [block for block in matcher.get_matching_blocks() if block.size]
    matched = sum(block.size for block in blocks)
    return matched, low + blocks[0].b, low + blocks[-1].b + blocks[-1].size


def _pieces(quote_words: Sequence[str], pages: Sequence[_Words]) -> list[_Piece]:
    """The quote cut into the longest runs of words that a page has together, longest first, in
    the quote's order. Words no page has beside a neighbour of theirs are left out."""
    index: dict[str, list[tuple[int, int]]] = {}
    for page_index, page in enumerate(pages):
        for position, word in enumerate(page.words):
            index.setdefault(word, []).append((page_index, position))
    taken = [False] * len(quote_words)
    pieces: list[_Piece] = []
    while (piece := _longest_piece(quote_words, taken, pages, index)) is not None:
        pieces.append(piece)
        taken[piece.start : piece.end] = [True] * piece.size
    return sorted(pieces, key=lambda piece: piece.start)


def _longest_piece(
    quote_words: Sequence[str],
    taken: Sequence[bool],
    pages: Sequence[_Words],
    index: dict[str, list[tuple[int, int]]],
) -> _Piece | None:
    """The longest run of words not yet taken that a page has together, with every place it is;
    None when no run of MIN_PIECE_WORDS is left."""
    best: _Piece | None = None
    for start in range(len(quote_words)):
        limit = start
        while limit < len(quote_words) and not taken[limit]:
            limit += 1
        runs: dict[tuple[int, int], int] = {}
        for page, first in index.get(quote_words[start], ()) if limit > start else ():
            words = pages[page].words
            size = 1
            while (
                start + size < limit
                and first + size < len(words)
                and words[first + size] == quote_words[start + size]
            ):
                size += 1
            runs[(page, first)] = size
        longest = max(runs.values(), default=0)
        if longest >= MIN_PIECE_WORDS and (best is None or longest > best.size):
            places = tuple(place for place, size in runs.items() if size == longest)
            best = _Piece(start, start + longest, places)
    return best


def _groups(pieces: Iterable[_Piece]) -> list[_Group]:
    """The pieces in the quote's order, grouped into passages: in a group each piece follows the
    one before it on the same page, at most MAX_GAP_WORDS words after it."""
    groups: list[_Group] = []
    for piece in pieces:
        grown = _place((*groups[-1].pieces, piece)) if groups else None
        if grown is not None:
            groups[-1] = grown
        else:
            page, first = piece.places[0]
            groups.append(_Group((piece,), page, first, first + piece.size))
    return groups


def _place(pieces: Sequence[_Piece]) -> _Group | None:
    """The pieces as one passage, when they follow one another on a page; else None."""
    for page, first in pieces[0].places:
        end = first + pieces[0].size
        for piece in pieces[1:]:
            follows = [
                start
                for at, start in piece.places
                if at == page and 0 <= start - end <= MAX_GAP_WORDS
            ]
            if not follows:
                break
            end = follows[0] + piece.size
        else:
            return _Group(tuple(pieces), page, first, end)
    return None
