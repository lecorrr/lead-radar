"""The alphabet a short text such as a reason is written in."""

from __future__ import annotations

import pytest

from lead_radar.letters import alphabet_of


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
