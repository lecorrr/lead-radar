"""The quote check: a reason stays only if its quote is on a page the model saw."""

from __future__ import annotations

from urllib.parse import unquote

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lead_radar.contracts import ModelPain, PageText
from lead_radar.quotes import (
    LINK_WORDS,
    ground_pains,
    normalize_quote,
    quote_link,
)
from lead_radar.signals import collapse


def test_quotes_survive_only_when_they_are_on_a_page() -> None:
    pages = [
        PageText(
            "https://f.ua/", "Клієнти надсилають первинні документи, а ми вносимо їх у BAS вручну."
        ),
        PageText("https://f.ua/jobs", "Шукаємо бухгалтера з первинної документації."),
    ]
    pains = [
        ModelPain(pain="manual entry", evidence="«ми вносимо їх у BAS вручну»."),
        ModelPain(pain="hiring", evidence="Шукаємо   бухгалтера з первинної документації"),
        ModelPain(pain="invented", evidence="ми обробляємо 10 000 документів на день"),
        ModelPain(pain="too short", evidence="первинні документи"),
        ModelPain(pain="again", evidence="ми вносимо їх у BAS вручну"),
    ]
    kept, dropped = ground_pains(pains, pages)
    assert [pain.text for pain in kept] == ["manual entry", "hiring"]
    assert [pain.page_url for pain in kept] == ["https://f.ua/", "https://f.ua/jobs"]
    assert dropped == 3


def test_a_kept_quote_is_in_the_sites_own_words_and_links_to_it() -> None:
    page = PageText("https://f.ua/pro-nas", "Зв’язок\nіз клієнтом — через МЕСЕНДЖЕРИ щодня.")
    kept, dropped = ground_pains(
        [ModelPain(pain="chats", evidence="«зв'язок із клієнтом - через месенджери»")], [page]
    )
    assert dropped == 0
    assert kept[0].evidence == "Зв’язок із клієнтом — через МЕСЕНДЖЕРИ"
    assert kept[0].link == quote_link("https://f.ua/pro-nas", kept[0].evidence)


WORD = st.text(alphabet="абвгґєжзиіїйклмнопрстюяABCabc’'«»-", min_size=1, max_size=8)
GAP = st.sampled_from([" ", "\n", "  ", " ", "\t"])


@given(st.lists(WORD, min_size=4, max_size=12), st.data())
def test_a_found_quote_is_the_pages_wording_of_it(words: list[str], data: st.DataObject) -> None:
    gaps = data.draw(st.lists(GAP, min_size=len(words) - 1, max_size=len(words) - 1))
    text = words[0] + "".join(gap + word for gap, word in zip(gaps, words[1:], strict=True))
    start = data.draw(st.integers(0, len(words) - 4))
    end = data.draw(st.integers(start + 4, len(words)))
    asked = " ".join(words[start:end]).upper()
    kept, _ = ground_pains([ModelPain(pain="p", evidence=asked)], [PageText("https://f.ua/", text)])
    for pain in kept:
        assert pain.evidence in collapse(text)
        assert normalize_quote(pain.evidence) in normalize_quote(asked)


def test_a_quote_link_opens_the_page_at_the_quote() -> None:
    link = quote_link("https://f.ua/pro-nas#team", "ми вносимо їх у BAS вручну")
    page, _, directive = link.partition("#:~:text=")
    assert page == "https://f.ua/pro-nas"
    assert unquote(directive) == "ми вносимо їх у BAS вручну"


def test_a_long_quote_is_linked_by_its_first_and_last_words() -> None:
    wording = "Клієнти надсилають первинні документи, а ми вносимо їх у BAS вручну"
    words = wording.split(" ")
    start, end = quote_link("https://f.ua/", wording).split("#:~:text=")[1].split(",")
    assert unquote(start) == " ".join(words[:LINK_WORDS])
    assert unquote(end) == " ".join(words[-LINK_WORDS:])


@pytest.mark.parametrize("wording", ["акти приймання-передачі", "акти, рахунки", "акти & рахунки"])
def test_the_separators_of_a_text_fragment_are_escaped(wording: str) -> None:
    directive = quote_link("https://f.ua/", wording).split("#:~:text=")[1]
    assert not set(directive) & {"-", ",", "&", " "}
    assert unquote(directive) == wording


def test_typographic_variants_match() -> None:
    assert normalize_quote("Зв\u2019язок \u2014 \u00abшвидкий\u00bb\u00a0тут") == normalize_quote(
        'зв\'язок - "швидкий" тут'
    )


@given(st.text())
def test_normalizing_twice_changes_nothing(text: str) -> None:
    once = normalize_quote(text)
    assert normalize_quote(once) == once
