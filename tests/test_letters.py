"""The alphabet a short text such as a reason is written in."""

from __future__ import annotations

import pytest

from lead_radar.letters import alphabet_of, language_of


@pytest.mark.parametrize(
    ("text", "alphabet"),
    [
        # reasons the model wrote on Ukrainian sites in the live runs
        pytest.param("Handling business disputes and collecting debt", "English", id="n8n-53"),
        pytest.param(
            "Handles company registrations and corporate documentation for foreign clients",
            "English",
            id="n8n-53, another",
        ),
        pytest.param(
            "Нотаріальні послуги involve documents and client matters", "English", id="half"
        ),
        pytest.param("Corporate law services", "English", id="no small words"),
        pytest.param(
            "Підготовка документів і супровід міжнародних реєстрацій", "Cyrillic", id="Ukrainian"
        ),
        pytest.param("Подготовка документов и сопровождение сделок", "Cyrillic", id="Russian"),
        pytest.param(
            "Підготовка документів для due diligence та аудиту",
            "Cyrillic",
            id="an English term in a Ukrainian reason",
        ),
        # tools are named in Latin letters, and a list of them is not English
        pytest.param("Облік у BAS, CRM, 1C, Telegram, Viber", None, id="tools"),
        pytest.param("CRM, ERP, 1C", None, id="only names"),
        pytest.param("Telegram bot", None, id="a name and one small word"),
        pytest.param("2024", None, id="no letters"),
        pytest.param("", None, id="empty"),
    ],
)
def test_the_alphabet_of_a_reason(text: str, alphabet: str | None) -> None:
    assert alphabet_of(text) == alphabet


def test_as_many_latin_as_cyrillic_letters_do_not_tell() -> None:
    assert alphabet_of("abc def абв где") is None


@pytest.mark.parametrize(
    ("text", "language"),
    [
        # the reasons beside Ukrainian openers in Airtable on 18 December
        pytest.param("Подготовка и обработка документов клиентов", "Russian", id="mlc.org.ua"),
        pytest.param("Сортировка и маршрутизация обращений", "Russian", id="nlf.com.ua"),
        pytest.param("Юристы проверяют документы", "Russian", id="a letter only Russian has"),
        pytest.param("Опрацювання документів і звернень", "Ukrainian", id="msp.ua"),
        pytest.param("Підготовка та обробка документів", "Ukrainian", id="expatpro.co"),
        pytest.param("Документи та договори", "Ukrainian", id="a small word only"),
        pytest.param("Обробка звернень клієнтів", "Ukrainian", id="a letter only"),
        # no letter or small word only one of them has: Cyrillic, which language not known
        pytest.param("Обработка документов", "Cyrillic", id="no sign"),
        pytest.param("Документи вносять у BAS вручну", "Cyrillic", id="no sign either"),
        # signs of both: not known either, rather than a guess
        pytest.param("Та же команда обрабатывает документы", "Cyrillic", id="signs of both"),
        pytest.param("Handling business disputes and collecting debt", "English", id="English"),
        pytest.param("Облік у BAS, CRM, 1C, Telegram, Viber", None, id="tools"),
    ],
)
def test_the_language_of_a_reason(text: str, language: str | None) -> None:
    assert language_of(text) == language
