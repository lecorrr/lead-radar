"""The letters a text is written in, which is how lead-radar tells languages apart: Latin from
Cyrillic, and Ukrainian from Russian by the letters only one of them uses. A short text such as a
reason may have none of those letters, so for one its small words count too. Pure."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal

Alphabet = Literal["English", "Cyrillic"]
# "Cyrillic" when a text shows no sign of which Cyrillic language it is in, or signs of both
TextLanguage = Literal["English", "Ukrainian", "Russian", "Cyrillic"]

# Latin words in a reason that make it English rather than a list of tools: lowercase, of three
# letters or more ("the", "documents"), where tools are names or capitals (CRM, 1C, Telegram).
MIN_ENGLISH_WORDS = 2

_UKRAINIAN_ONLY = frozenset("іїєґ")
_RUSSIAN_ONLY = frozenset("ыэъё")
_ENGLISH_WORD = re.compile(r"\b[a-z]{3,}\b")
_WORD = re.compile(r"[^\W\d_]+")
# Small words only one of the two languages has: "и" where Ukrainian says "і" or "та", "что"
# where it says "що". Each is common in a reason, so a few words are enough to tell.
_UKRAINIAN_WORDS = frozenset(
    {"і", "й", "та", "що", "або", "як", "від", "також", "який", "яка", "яке", "які", "це", "з"}
)
_RUSSIAN_WORDS = frozenset(
    {"и", "что", "или", "это", "как", "от", "также", "который", "которая", "которые", "с", "к"}
)


@dataclass(frozen=True, slots=True)
class Letters:
    cyrillic: int
    latin: int
    ukrainian: int  # letters only Ukrainian uses
    russian: int  # letters only Russian uses

    @classmethod
    def of(cls, text: str) -> Letters:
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


def alphabet_of(text: str) -> Alphabet | None:
    """How a short text such as a reason is written: "Cyrillic" when most of its letters are,
    "English" when most are Latin and it has at least MIN_ENGLISH_WORDS lowercase words of three
    letters or more, so a Ukrainian reason that names tools is not taken for English; None when
    the letters do not tell."""
    letters = Letters.of(text)
    if letters.cyrillic > letters.latin:
        return "Cyrillic"
    if letters.latin > letters.cyrillic and len(_ENGLISH_WORD.findall(text)) >= MIN_ENGLISH_WORDS:
        return "English"
    return None


def language_of(text: str) -> TextLanguage | None:
    """The language of a short text such as a reason: English as `alphabet_of` tells it; for a
    Cyrillic one, Ukrainian or Russian when it has letters or small words only that language
    has and none only the other has, else "Cyrillic"; None when the letters do not tell."""
    alphabet = alphabet_of(text)
    if alphabet != "Cyrillic":
        return alphabet
    letters = Letters.of(text)
    words = set(_WORD.findall(text.casefold()))
    ukrainian = letters.ukrainian > 0 or not words.isdisjoint(_UKRAINIAN_WORDS)
    russian = letters.russian > 0 or not words.isdisjoint(_RUSSIAN_WORDS)
    if ukrainian != russian:
        return "Ukrainian" if ukrainian else "Russian"
    return "Cyrillic"
