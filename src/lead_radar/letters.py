"""The letters a text is written in, which is how lead-radar tells languages apart: Latin from
Cyrillic, and Ukrainian from Russian by the letters only one of them uses. Pure."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal

Alphabet = Literal["English", "Cyrillic"]

# Latin words in a reason that make it English rather than a list of tools: lowercase, of three
# letters or more ("the", "documents"), where tools are names or capitals (CRM, 1C, Telegram).
MIN_ENGLISH_WORDS = 2

_UKRAINIAN_ONLY = frozenset("іїєґ")
_RUSSIAN_ONLY = frozenset("ыэъё")
_ENGLISH_WORD = re.compile(r"\b[a-z]{3,}\b")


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
