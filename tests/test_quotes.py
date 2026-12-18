"""The quote check: a reason stays only if its quote is on a page the model saw."""

from __future__ import annotations

from urllib.parse import unquote

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from lead_radar.contracts import ModelPain, PageText, Unbacked
from lead_radar.quotes import (
    LINK_WORDS,
    QuoteCheck,
    check_quotes,
    describe_unbacked,
    fold,
    ground_pains,
    normalize_quote,
    quote_link,
    unbacked_flag,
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
    assert dropped == Unbacked(too_short=1, not_on_site=1, repeated=1)


def check_one(quote: str, *pages: PageText) -> QuoteCheck:
    [checked] = check_quotes([ModelPain(pain="p", evidence=quote)], list(pages))
    return checked


def test_each_dropped_reason_says_why_and_whether_its_quote_is_on_the_page() -> None:
    page = PageText(
        "https://f.ua/",
        "Наші послуги. Бухгалтерський супровід ФОП. Клієнти надсилають первинні документи, а ми "
        "вносимо їх у BAS вручну.",
    )
    pains = [
        ModelPain(pain="kept", evidence="ми вносимо їх у BAS вручну"),
        ModelPain(pain="a heading", evidence="Бухгалтерський супровід ФОП"),
        ModelPain(pain="short and made up", evidence="Податковий аудит"),
        ModelPain(pain="made up", evidence="ми обробляємо тисячі документів щодня"),
        ModelPain(pain="again", evidence="«Ми вносимо їх, у BAS вручну!»"),
    ]
    checks = check_quotes(pains, [page])
    assert [(check.problem, check.on_page) for check in checks] == [
        (None, True),
        ("too short", True),
        ("too short", False),
        ("not on the site", False),
        ("repeated", True),  # the same words as the first quote, with other marks
    ]
    assert ground_pains(pains, [page])[1] == Unbacked(too_short=2, not_on_site=1, repeated=1)


def test_a_quote_of_marks_alone_is_not_on_the_site() -> None:
    checked = check_one("- - - - -", PageText("https://f.ua/", "Ми ведемо облік клієнтів."))
    assert (checked.problem, checked.on_page) == ("not on the site", False)


def test_the_reasons_left_out_are_described_by_why() -> None:
    assert unbacked_flag(Unbacked()) is None
    assert unbacked_flag(Unbacked(too_short=2, not_on_site=1)) == (
        "3 reason(s) dropped: 2 quote(s) under 4 words, 1 quote(s) not on the site"
    )
    assert describe_unbacked(Unbacked(repeated=1)) == ["1 quote(s) repeated"]


def test_a_list_with_bullets_between_its_items_is_one_quote() -> None:
    # from run n8n-47: dropped by 0.6.2 for the space before the first bullet
    page = PageText(
        "https://www.expatpro.co/sferi-praktiki/setupacompanyinukraine/",
        "Сфери експертизи ♦ ВИЗНАЧЕННЯ ТИПУ БІЗНЕСУ♦ ПІДГОТОВКА КОРПОРАТИВНИХ ДОКУМЕНТІВ♦ "
        "КОНСУЛЬТУВАННЯ З ПИТАНЬ БУХГАЛТЕРІЇ",
    )
    checked = check_one(
        "СФЕРИ ЕКСПЕРТИЗИ♦ ВИЗНАЧЕННЯ ТИПУ БІЗНЕСУ♦ ПІДГОТОВКА КОРПОРАТИВНИХ ДОКУМЕНТІВ♦ "
        "КОНСУЛЬТУВАННЯ З ПИТАНЬ БУХГАЛТЕРІЇ",
        page,
    )
    assert checked.kept is not None
    assert checked.kept.evidence == page.text


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("Податкові суми, ведемо облік клієнтів у таблицях.", None),  # "ми" ends "суми"
        ("Ми, ведемо облік клієнтів у таблицяхExcel.", None),  # the last word runs on
        (  # the first match starts inside "суми"; the second is the quote
            "Податкові суми, ведемо облік клієнтів у таблицях; ми, ведемо облік клієнтів у "
            "таблицях.",
            "ми, ведемо облік клієнтів у таблицях",
        ),
    ],
)
def test_a_quote_found_by_its_letters_starts_and_ends_where_words_do(
    text: str, kept: str | None
) -> None:
    checked = check_one("ми ведемо облік клієнтів у таблицях", PageText("https://f.ua/", text))
    assert (checked.kept.evidence if checked.kept else None) == kept


# Latin letters that look like Cyrillic ones, upper or lower case, and other forms of a letter.
LATIN_FOR = {
    "A": "а", "B": "в", "c": "с", "e": "е", "H": "н", "i": "і", "K": "к", "M": "м", "o": "о",
    "p": "р", "T": "т", "x": "х", "y": "у", "\u00ef": "ї", "\u00eb": "е", "ё": "е",
}  # fmt: skip


@pytest.mark.parametrize(("latin", "cyrillic"), [*LATIN_FOR.items()])
def test_a_latin_look_alike_of_a_cyrillic_letter_does_not_drop_a_quote(
    latin: str, cyrillic: str
) -> None:
    page = PageText("https://f.ua/", f"ми ведемо {cyrillic}блік клієнтів у таблицях")
    checked = check_one(f"ми ведемо {latin}блік клієнтів у таблицях", page)
    assert checked.kept is not None
    assert checked.kept.evidence == page.text


@pytest.mark.parametrize(
    ("text", "quote", "evidence"),
    [
        (
            "Ми ведемо бух\u00adгалтерський облік для бізнесу",
            "ми ведемо бухгалтерський облік для бізнесу",
            "Ми ведемо бух\u00adгалтерський облік для бізнесу",
        ),
        (
            "Ми ведемо \u200b облік клієнтів у таблицях \u200b",
            "ми ведемо облік клієнтів у таблицях",
            "Ми ведемо \u200b облік клієнтів у таблицях",
        ),
        (
            "Ми ведемо облік клієнтів у таблицях",
            "ми ведемо облік клієнтів у таблицях \u200b",
            "Ми ведемо облік клієнтів у таблицях",
        ),
    ],
)
def test_an_invisible_mark_does_not_drop_a_quote(text: str, quote: str, evidence: str) -> None:
    checked = check_one(quote, PageText("https://f.ua/", text))
    assert checked.kept is not None
    assert checked.kept.evidence == evidence


def test_folding_leaves_no_space_where_an_invisible_mark_was() -> None:
    assert fold("ми ведемо \u200b облік \u200b") == "ми ведемо облік"
    assert fold("бух\u00adгалтерський облік") == "бухгалтерський облік"
    assert fold(normalize_quote("Ми, ведемо облік!"), letters_only=True) == "миведемооблік"


LETTERS = "абвгдежзиклмнпрстуфхцчшщюяіїє"
WORDS = st.lists(st.text(alphabet=LETTERS, min_size=2, max_size=8), min_size=6, max_size=30)
GAPS = st.sampled_from([" ", "\n", ", ", ". ", " - ", " ♦ ", "♦ ", ""])
LOOK_ALIKES = {"а": "a", "е": "e", "і": "i", "к": "k", "о": "o", "р": "p", "с": "c", "х": "x"}


def passage_of(words: list[str], data: st.DataObject) -> tuple[int, int]:
    start = data.draw(st.integers(0, len(words) - 4))
    return start, data.draw(st.integers(start + 4, min(len(words), start + 12)))


@given(WORDS, st.data())
def test_a_quote_whose_page_has_other_marks_between_its_words_is_kept_in_the_pages_words(
    words: list[str], data: st.DataObject
) -> None:
    gaps = data.draw(st.lists(GAPS, min_size=len(words) - 1, max_size=len(words) - 1))
    text = words[0] + "".join(gap + word for gap, word in zip(gaps, words[1:], strict=True))
    start, end = passage_of(words, data)
    # the passage begins and ends where words of the page do, not inside words glued together
    assume(start == 0 or gaps[start - 1])
    assume(end == len(words) or gaps[end - 1])
    quote = " ".join(words[start:end])
    checked = check_one(quote, PageText("https://f.ua/", text))
    assert checked.kept is not None
    letters = fold(normalize_quote(checked.kept.evidence), letters_only=True)
    assert letters == fold(normalize_quote(quote), letters_only=True)
    assert checked.kept.evidence in collapse(text)


@given(WORDS, st.data())
def test_a_quote_with_a_latin_letter_for_a_cyrillic_one_is_kept_in_the_pages_words(
    words: list[str], data: st.DataObject
) -> None:
    start, end = passage_of(words, data)
    passage = " ".join(words[start:end])
    at = [i for i, char in enumerate(passage) if char in LOOK_ALIKES]
    assume(at)
    i = data.draw(st.sampled_from(at))
    quote = passage[:i] + LOOK_ALIKES[passage[i]] + passage[i + 1 :]
    checked = check_one(quote, PageText("https://f.ua/", " ".join(words)))
    assert checked.kept is not None
    assert checked.kept.evidence == passage


def test_a_kept_quote_is_in_the_sites_own_words_and_links_to_it() -> None:
    page = PageText("https://f.ua/pro-nas", "Зв’язок\nіз клієнтом — через МЕСЕНДЖЕРИ щодня.")
    kept, dropped = ground_pains(
        [ModelPain(pain="chats", evidence="«зв'язок із клієнтом - через месенджери»")], [page]
    )
    assert dropped == Unbacked()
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
