"""Why a quote is not on the site: each cause, with the text that shows it."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lead_radar.contracts import PageText
from lead_radar.quote_causes import CLOSE_ALIKE, explain

UKRAINIAN = PageText(
    "https://f.ua/",
    "Наша компанія заснована у 2010 році. Ми ведемо облік усіх клієнтів у звичайних таблицях "
    "Excel та надсилаємо звіти електронною поштою.\nПослуги\nБухгалтерський облік\nПодаткова "
    "звітність для ФОП. Працюємо з ФОП та ТОВ по всій Україні. Вартість послуг залежить від "
    "кількості документів. Ми працюємо з Києвом та областю.",
)
RUSSIAN = PageText(
    "https://f.ua/ru/",
    "Бухгалтерский учет для ФЛП и ООО. Мы ведем учет клиентов в таблицах Excel и отправляем "
    "клиентам еженедельные отчеты по электронной почте.",
)
JOINED = "Наша компанія заснована у 2010 році, вартість послуг залежить від кількості документів"
SHORT_UKRAINIAN = PageText(
    "https://f.ua/uk/", "Бухгалтерський облік для ФОП та ТОВ. Податкова звітність щокварталу."
)


@pytest.mark.parametrize(
    ("quote", "pages", "cause", "shown"),
    [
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


def test_without_pages_the_quote_is_its_own_words() -> None:
    explanation = explain("ми ведемо облік клієнтів у таблицях", [])
    assert explanation.cause == "own words"
    assert explanation.passages == ()


@given(st.text(max_size=200), st.lists(st.text(max_size=300), max_size=3))
def test_any_quote_and_pages_get_an_explanation(quote: str, texts: list[str]) -> None:
    pages = [PageText(f"https://f.ua/{index}", text) for index, text in enumerate(texts)]
    explanation = explain(quote, pages)
    for passage in explanation.passages:
        assert passage.page_url in {page.url for page in pages}
        assert passage.alike is None or 0.0 <= passage.alike <= 1.0
