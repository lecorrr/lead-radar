"""Why a quote is not on the site: each cause, with the text that shows it, and the report."""

from __future__ import annotations

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from lead_radar.contracts import ModelPain, PageText
from lead_radar.quote_causes import CLOSE_ALIKE, explain
from lead_radar.quotes import check_quotes

UKRAINIAN = PageText(
    "https://f.ua/",
    "Наша компанія заснована у 2010 році. Ми ведемо облік усіх клієнтів у звичайних таблицях "
    "Excel та надсилаємо звіти електронною поштою.\nПослуги\nБухгалтерський облік\nПодаткова "
    "звітність для ФОП. Працюємо з ФОП та ТОВ по всій Україні. Вартість послуг залежить від "
    "кількості документів. Ми працюємо з K\u0438\u0454вом та областю.",  # a Latin K in Києвом
)
RUSSIAN = PageText(
    "https://f.ua/ru/",
    "Бухгалтерский учет для ФЛП и ООО. Мы ведем учет клиентов в таблицах Excel и отправляем "
    "клиентам еженедельные отчеты по электронной почте.",
)
# Latin letters that look like Cyrillic ones, upper or lower case, and other forms of a letter.
LATIN_FOR = {
    "A": "а", "B": "в", "c": "с", "e": "е", "H": "н", "i": "і", "K": "к", "M": "м", "o": "о",
    "p": "р", "T": "т", "x": "х", "y": "у", "\u00ef": "ї", "\u00eb": "е", "ё": "е",
}  # fmt: skip
JOINED = "Наша компанія заснована у 2010 році, вартість послуг залежить від кількості документів"
SHORT_UKRAINIAN = PageText(
    "https://f.ua/uk/", "Бухгалтерський облік для ФОП та ТОВ. Податкова звітність щокварталу."
)


@pytest.mark.parametrize(
    ("quote", "pages", "cause", "shown"),
    [
        (
            "Ми працюємо з Києвом та областю",
            [UKRAINIAN],
            "look-alike characters",
            ["Ми працюємо з K\u0438\u0454вом та областю"],
        ),
        (
            "Послуги: бухгалтерський облік, податкова звітність",
            [UKRAINIAN],
            "spacing or punctuation",
            ["Послуги Бухгалтерський облік Податкова звітність"],
        ),
        (
            "Ми ведемо облік клієнтів у таблицях Excel",
            [RUSSIAN],
            "another language",
            ["Мы ведем учет клиентов в таблицах Excel"],
        ),
        (
            "Ми надсилаємо клієнтам щотижневі звіти електронною поштою",
            [SHORT_UKRAINIAN, RUSSIAN],
            "another language",
            ["и отправляем клиентам еженедельные отчеты по электронной почте."],
        ),
        (
            JOINED,
            [UKRAINIAN],
            "joined",
            [
                "Наша компанія заснована у 2010 році",
                "Вартість послуг залежить від кількості документів",
            ],
        ),
        (
            "Ми ведемо облік клієнтів у таблицях Excel",
            [UKRAINIAN],
            "words left out",
            ["Ми ведемо облік усіх клієнтів у звичайних таблицях Excel"],
        ),
        (
            "Ми ведем облік усіма клієнтам у звичайним таблицях Excel та надсилаєм звіти",
            [UKRAINIAN],
            "changed words",
            ["Ми ведемо облік усіх клієнтів у звичайних таблицях Excel та надсилаємо звіти"],
        ),
        (
            "Ми автоматизуємо обробку замовлень з інтернет-магазину",
            [UKRAINIAN],
            "own words",
            None,
        ),
    ],
)
def test_each_cause_comes_with_the_text_that_shows_it(
    quote: str, pages: list[PageText], cause: str, shown: list[str] | None
) -> None:
    explanation = explain(quote, pages)
    assert explanation.cause == cause
    if shown is not None:
        assert [passage.wording for passage in explanation.passages] == shown
    for passage in explanation.passages:
        assert passage.page_url in {page.url for page in pages}


def test_a_translated_quote_names_both_languages() -> None:
    explanation = explain("Ми ведемо облік клієнтів у таблицях Excel", [RUSSIAN])
    assert explanation.detail == "the quote is in Ukrainian, the pages in Russian"
    bilingual = explain(
        "Ми надсилаємо клієнтам щотижневі звіти електронною поштою", [SHORT_UKRAINIAN, RUSSIAN]
    )
    assert bilingual.detail == "the quote is in Ukrainian, the closest text in Russian"


def test_a_joined_quote_shows_its_pieces_without_a_likeness() -> None:
    explanation = explain(JOINED, [UKRAINIAN])
    assert explanation.detail == "its pieces are in 2 places"
    assert [passage.alike for passage in explanation.passages] == [None, None]


def test_an_invisible_mark_in_a_word_is_a_look_alike() -> None:
    page = PageText("https://f.ua/", "Ми ведемо бух\u00adгалтерський облік для малого бізнесу")
    explanation = explain("ми ведемо бухгалтерський облік для малого бізнесу", [page])
    assert explanation.cause == "look-alike characters"
    assert explanation.passages[0].wording == page.text


def test_an_invisible_mark_between_words_leaves_one_space() -> None:
    page = PageText("https://f.ua/", "Ми ведемо \u200b облік клієнтів у таблицях \u200b")
    explanation = explain("ми ведемо облік клієнтів у таблицях", [page])
    assert explanation.cause == "look-alike characters"
    assert explanation.passages[0].wording == "Ми ведемо \u200b облік клієнтів у таблицях"


def test_a_quote_in_english_from_a_ukrainian_site_is_another_language() -> None:
    explanation = explain(
        "We keep the records of all clients in ordinary Excel tables", [UKRAINIAN]
    )
    assert explanation.cause == "another language"
    assert explanation.detail == "the quote is in Latin letters, the pages in Ukrainian"


def test_a_ukrainian_quote_from_an_english_site_is_another_language() -> None:
    page = PageText("https://f.ua/en/", "We keep the records of all clients in Excel tables.")
    explanation = explain("Ми ведемо облік усіх клієнтів у таблицях Excel", [page])
    assert explanation.detail == "the quote is in Ukrainian, the pages in Latin letters"


def test_a_long_run_of_the_quote_on_a_page_with_a_word_changed_is_changed_words() -> None:
    explanation = explain("Ми ведемо облік усіх клієнтів у звичайних таблицях Google", [UKRAINIAN])
    assert explanation.cause == "changed words"
    assert explanation.passages[0].wording == ("Ми ведемо облік усіх клієнтів у звичайних таблицях")


def test_a_passage_with_the_models_own_words_added_is_changed_words() -> None:
    explanation = explain(
        "Ми ведемо облік усіх клієнтів у звичайних таблицях, тому часто губимо важливі документи",
        [UKRAINIAN],
    )
    assert explanation.cause == "changed words"
    assert explanation.passages[0].wording == ("Ми ведемо облік усіх клієнтів у звичайних таблицях")


def test_the_quotes_words_in_another_order_are_its_own_words_not_joined() -> None:
    explanation = explain("таблицях клієнтів звіти облік Excel поштою", [UKRAINIAN])
    assert explanation.cause == "own words"


def test_a_paraphrase_is_its_own_words_however_alike() -> None:
    explanation = explain(
        "Ми ведемо облік клієнтів в Google Sheets і пересилаємо звіти", [UKRAINIAN]
    )
    assert explanation.cause == "own words"
    assert 0.5 < (explanation.passages[0].alike or 0) < CLOSE_ALIKE


def test_a_near_copy_with_most_words_in_another_form_is_changed_words() -> None:
    explanation = explain(
        "Ми ведемо обліку всіх клієнтам у звичайних таблиці Excell і надсилаємо звітів",
        [UKRAINIAN],
    )
    assert explanation.cause == "changed words"
    assert (explanation.passages[0].alike or 0) >= CLOSE_ALIKE


def test_a_word_left_out_after_the_first_is_words_left_out() -> None:
    explanation = explain("Ми облік усіх клієнтів у звичайних таблицях Excel", [UKRAINIAN])
    assert explanation.cause == "words left out"
    assert explanation.passages[0].wording == (
        "Ми ведемо облік усіх клієнтів у звичайних таблицях Excel"
    )


def test_a_changed_sentence_in_english_on_a_ukrainian_page_is_not_a_translation() -> None:
    page = PageText(
        "https://f.ua/", UKRAINIAN.text + " We keep the books of all our clients in Excel."
    )
    explanation = explain("We keep the books of all our customers in Excel", [page])
    assert explanation.cause == "changed words"


def test_two_common_words_of_a_short_quote_are_not_a_passage() -> None:
    explanation = explain("доставляємо товари по всій", [UKRAINIAN])  # the page has "по всій"
    assert explanation.cause == "own words"


def test_a_quote_with_letters_of_both_languages_is_not_called_a_translation() -> None:
    explanation = explain("мы ведемо облік клієнтів у таблицях", [RUSSIAN])
    assert explanation.cause == "own words"
    assert explanation.passages[0].wording == "Мы ведем учет клиентов в таблицах"


def test_a_page_in_another_language_must_be_clearly_closer_to_be_the_original() -> None:
    quote = "Ми надсилаємо клієнтам щотижневі звіти електронною поштою"
    alike_in_ukrainian = PageText(
        "https://f.ua/uk/", "Звіти надсилаються клієнтам електронною поштою щомісяця."
    )
    assert explain(quote, [SHORT_UKRAINIAN, RUSSIAN]).cause == "another language"
    assert explain(quote, [alike_in_ukrainian, RUSSIAN]).cause == "own words"


@pytest.mark.parametrize(("latin", "cyrillic"), [*LATIN_FOR.items()])
def test_each_latin_look_alike_of_a_cyrillic_letter_is_folded(latin: str, cyrillic: str) -> None:
    page = PageText("https://f.ua/", f"ми ведемо {cyrillic}блік клієнтів у таблицях")
    explanation = explain(f"ми ведемо {latin}блік клієнтів у таблицях", [page])
    assert explanation.cause == "look-alike characters"
    assert explanation.passages[0].wording == page.text


def test_an_invisible_mark_ending_the_quote_leaves_no_space() -> None:
    page = PageText("https://f.ua/", "Ми ведемо облік клієнтів у таблицях")
    explanation = explain("ми ведемо облік клієнтів у таблицях \u200b", [page])
    assert explanation.cause == "look-alike characters"


def test_without_pages_the_quote_is_its_own_words() -> None:
    explanation = explain("ми ведемо облік клієнтів у таблицях", [])
    assert explanation.cause == "own words"
    assert explanation.passages == ()


LETTERS = "абвгдежзиклмнпрстуфхцчшщюяіїє"
WORDS = st.lists(st.text(alphabet=LETTERS, min_size=2, max_size=8), min_size=6, max_size=30)
GAPS = st.sampled_from([" ", "\n", ", ", ". ", " - ", ""])
LATIN_LOOK_ALIKES = {"а": "a", "е": "e", "і": "i", "к": "k", "о": "o", "р": "p", "с": "c"}


def passage_of(words: list[str], data: st.DataObject) -> tuple[int, int]:
    start = data.draw(st.integers(0, len(words) - 4))
    return start, data.draw(st.integers(start + 4, min(len(words), start + 12)))


def dropped_by_the_check(quote: str, page: PageText) -> bool:
    [checked] = check_quotes([ModelPain(pain="p", evidence=quote)], [page])
    return checked.problem == "not on the site"


@given(WORDS, st.data())
def test_a_quote_whose_page_has_other_marks_between_its_words_is_spacing(
    words: list[str], data: st.DataObject
) -> None:
    gaps = data.draw(st.lists(GAPS, min_size=len(words) - 1, max_size=len(words) - 1))
    text = words[0] + "".join(gap + word for gap, word in zip(gaps, words[1:], strict=True))
    page = PageText("https://f.ua/", text)
    start, end = passage_of(words, data)
    quote = " ".join(words[start:end])
    assume(dropped_by_the_check(quote, page))
    assert explain(quote, [page]).cause == "spacing or punctuation"


@given(WORDS, st.data())
def test_a_quote_with_a_latin_letter_for_a_cyrillic_one_is_a_look_alike(
    words: list[str], data: st.DataObject
) -> None:
    start, end = passage_of(words, data)
    passage = " ".join(words[start:end])
    at = next((i for i, char in enumerate(passage) if char in LATIN_LOOK_ALIKES), None)
    assume(at is not None)
    assert at is not None
    quote = passage[:at] + LATIN_LOOK_ALIKES[passage[at]] + passage[at + 1 :]
    page = PageText("https://f.ua/", " ".join(words))
    assert dropped_by_the_check(quote, page)
    explanation = explain(quote, [page])
    assert explanation.cause == "look-alike characters"
    assert explanation.passages[0].wording == passage


@given(st.text(max_size=200), st.lists(st.text(max_size=300), max_size=3))
def test_any_quote_and_pages_get_an_explanation(quote: str, texts: list[str]) -> None:
    pages = [PageText(f"https://f.ua/{index}", text) for index, text in enumerate(texts)]
    explanation = explain(quote, pages)
    for passage in explanation.passages:
        assert passage.page_url in {page.url for page in pages}
        assert passage.alike is None or 0.0 <= passage.alike <= 1.0
