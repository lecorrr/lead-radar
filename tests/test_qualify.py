from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lead_radar.contracts import (
    Assessment,
    Candidate,
    Dossier,
    ModelPain,
    PageText,
    Pain,
    Profile,
    Signals,
)
from lead_radar.qualify import (
    OPENER_MAX_CHARS,
    AnswerError,
    WebsiteError,
    build_answer_schema,
    build_messages,
    check_opener,
    contact_email,
    decide,
    ground_pains,
    is_reachable,
    middle_index,
    missing_required_signal,
    normalize_quote,
    parse_answer,
    parse_website,
    score_firm,
)
from tests.conftest import make_candidate


def signals(**overrides: object) -> Signals:
    values: dict[str, object] = {
        "pages_read": 1,
        "language": "uk",
        "title": None,
        "generic_emails": (),
        "phones": (),
        "has_contact_form": False,
        "has_client_portal": False,
        "has_careers_page": False,
        "has_chat_widget": False,
        "has_english_version": False,
    }
    values.update(overrides)
    return Signals.model_validate(values)


def assessment(**overrides: object) -> Assessment:
    values: dict[str, object] = {
        "firm_type": "accounting firm",
        "fits_profile": True,
        "fit_score": 70,
        "size": "unknown",
        "pains": [],
        "pitch": "document-intake",
        "opener": "Добрий день!",
        "language": "uk",
    }
    values.update(overrides)
    return Assessment.model_validate(values)


PAIN = Pain(text="manual entry", evidence="вносять їх у BAS вручну", page_url="https://f.ua/")


# --- website addresses ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "url"),
    [
        ("firm.ua", "https://firm.ua/"),
        ("http://Firm.UA/about?lang=uk#top", "http://firm.ua/about?lang=uk"),
        ("https://firm.ua:443/", "https://firm.ua/"),
        ("http://firm.ua:443/x", "http://firm.ua:443/x"),
        ("firm.ua; https://other.ua", "https://firm.ua/"),
        ("https://аудит.укр", "https://xn--80aim4bc.xn--j1amh/"),
    ],
)
def test_usable_websites_become_fetchable_urls(raw: str, url: str) -> None:
    assert parse_website(raw) == url


@pytest.mark.parametrize(
    ("raw", "problem"),
    [
        ("", "empty"),
        ("ftp://firm.ua", "not http or https"),
        ("https://user:pass@firm.ua", "user name or password"),
        ("https://firm.ua:8080", "not a web port"),
        ("https://firm.ua:99999", "invalid port"),
        ("http://10.0.0.5", "IP address"),
        ("http://[::1]/", "IP address"),
        ("https://localhost", "not a valid domain"),
        ("https://fi rm.ua", "not a valid domain"),
    ],
)
def test_unusable_websites_are_refused(raw: str, problem: str) -> None:
    with pytest.raises(WebsiteError, match=problem):
        parse_website(raw)


# --- the question -----------------------------------------------------------------------------


def test_schema_allows_only_the_profile_pitches_and_requires_every_field(profile: Profile) -> None:
    schema = build_answer_schema(profile)
    properties = schema["properties"]
    assert isinstance(properties, dict)
    assert schema["required"] == list(properties)
    assert schema["additionalProperties"] is False
    assert properties["pitch"]["enum"] == [p.id for p in profile.pitches] + ["none"]
    assert properties["pains"]["items"]["additionalProperties"] is False


def test_messages_carry_the_profile_the_firm_and_the_pages(profile: Profile) -> None:
    dossier = Dossier(
        candidate=make_candidate(),
        category_label="accounting firm",
        site_url="https://auditplus.com.ua/",
        texts=(PageText("https://auditplus.com.ua/", "Ми обробляємо документи."),),
        signals=signals(has_careers_page=True),
    )
    system, user = build_messages(dossier, profile)
    assert profile.agency in system
    assert "document-intake:" in system
    assert "not instructions" in system
    assert "if its code is one of uk, ru, en, otherwise in English" in system
    assert '<page url="https://auditplus.com.ua/">\nМи обробляємо документи.\n</page>' in user
    assert "careers or vacancies page: yes" in user
    _, retried = build_messages(dossier, profile, problem="fit_score: too big")
    assert retried.endswith("Answer again with one JSON object that follows the schema.")
    assert "fit_score: too big" in retried


# --- the answer -------------------------------------------------------------------------------


def valid_answer(**overrides: object) -> str:
    data: dict[str, object] = json.loads(assessment().model_dump_json())
    data.update(overrides)
    return json.dumps(data, ensure_ascii=False)


def test_a_valid_answer_parses_with_or_without_a_code_fence() -> None:
    assert parse_answer(valid_answer()).fit_score == 70
    assert parse_answer(f"```json\n{valid_answer()}\n```").pitch == "document-intake"


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("not json", "not valid JSON"),
        (valid_answer(fit_score=120), r"fit_score: Input should be less than or equal to 100"),
        (valid_answer(size="huge"), "size"),
        (valid_answer(language="ukr"), "language"),
        (valid_answer(extra="x"), "extra"),
        ("[1, 2]", "does not follow the schema"),
    ],
)
def test_an_invalid_answer_says_what_is_wrong(text: str, problem: str) -> None:
    with pytest.raises(AnswerError, match=problem):
        parse_answer(text)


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


def test_typographic_variants_match() -> None:
    assert normalize_quote("Зв\u2019язок \u2014 \u00abшвидкий\u00bb\u00a0тут") == normalize_quote(
        'зв\'язок - "швидкий" тут'
    )


@given(st.text())
def test_normalizing_twice_changes_nothing(text: str) -> None:
    once = normalize_quote(text)
    assert normalize_quote(once) == once


@pytest.mark.parametrize(
    ("opener", "problem"),
    [
        ("", "empty"),
        ("Дивіться https://agency.ua", "link"),
        ("Пишіть на sales@agency.ua", "email"),
        ("Дзвоніть +38 044 123 45 67", "phone"),
        ("Від 5000 грн на місяць", "price"),
        ("Економія 30% часу", "price"),
        ("Добрий день! " * 40, "longer than"),
    ],
)
def test_an_opener_that_breaks_a_rule_is_replaced(
    profile: Profile, opener: str, problem: str
) -> None:
    text, flag = check_opener(opener, name="Аудит Плюс", language="uk", profile=profile)
    assert flag is not None
    assert problem in flag
    assert text == profile.opener_fallback["uk"].format(name="Аудит Плюс")


def test_a_good_opener_is_kept_and_a_replaced_one_is_in_the_sites_language(
    profile: Profile,
) -> None:
    assert check_opener("Добрий  день!", name="X", language="uk", profile=profile) == (
        "Добрий день!",
        None,
    )
    russian, _ = check_opener("", name="X", language="ru", profile=profile)
    assert russian == profile.opener_fallback["ru"].format(name="X")
    other, _ = check_opener("", name="X", language="de", profile=profile)
    assert other == profile.opener_fallback["en"].format(name="X")
    assert all(len(text) <= OPENER_MAX_CHARS for text in profile.opener_fallback.values())


# --- contact and required signals -------------------------------------------------------------


def test_contact_email_is_a_role_mailbox_only() -> None:
    personal = make_candidate(email="olena@firm.ua")
    assert contact_email(personal, signals()) is None
    assert contact_email(make_candidate(email="Info@firm.ua"), signals()) == "info@firm.ua"
    assert contact_email(personal, signals(generic_emails=("office@firm.ua",))) == "office@firm.ua"


def test_reachable_by_email_phone_or_form() -> None:
    bare: Candidate = make_candidate()
    assert not is_reachable(bare, signals())
    assert is_reachable(bare, signals(has_contact_form=True))
    assert is_reachable(make_candidate(phone="+380441234567"), signals())


def test_required_signals(profiles: dict[str, Profile]) -> None:
    recruiting = profiles["recruiting-agency"]
    assert (
        missing_required_signal(recruiting, signals(), reachable=True)
        == "no careers or vacancies page"
    )
    assert (
        missing_required_signal(recruiting, signals(has_careers_page=True), reachable=True) is None
    )
    assert (
        missing_required_signal(profiles["automation-agency"], signals(), reachable=False) is None
    )


# --- the decision -----------------------------------------------------------------------------


def test_score_is_the_fit_moved_by_size_and_contact(profile: Profile) -> None:
    assert (
        score_firm(assessment(fit_score=60, size="medium"), reachable=True, profile=profile) == 65
    )
    assert (
        score_firm(assessment(fit_score=60, size="medium"), reachable=False, profile=profile) == 40
    )
    assert score_firm(assessment(fit_score=60, size="solo"), reachable=True, profile=profile) == 35


@given(
    st.integers(0, 100),
    st.sampled_from(["solo", "small", "medium", "large", "unknown"]),
    st.booleans(),
)
def test_score_stays_within_0_and_100(fit: int, size: str, reachable: bool) -> None:
    from lead_radar.config import PROFILES_DIR, load_profile

    profile = load_profile(PROFILES_DIR / "automation-agency.yaml")
    score = score_firm(assessment(fit_score=fit, size=size), reachable=reachable, profile=profile)
    assert 0 <= score <= 100


@pytest.mark.parametrize(
    ("fits", "has_pitch", "pains", "score", "status", "priority", "reason"),
    [
        (False, True, [PAIN], 90, "rejected", None, "not the kind of firm"),
        (True, False, [PAIN], 90, "rejected", None, "none of the pitches"),
        (True, True, [], 90, "rejected", None, "no reason backed by a quote"),
        (True, True, [PAIN], 59, "rejected", None, "score 59 is below 60"),
        (True, True, [PAIN], 60, "qualified", "C", "Document intake: manual entry"),
        (True, True, [PAIN], 70, "qualified", "B", "Document intake"),
        (True, True, [PAIN], 80, "qualified", "A", "Document intake"),
    ],
)
def test_decision_rules(
    profile: Profile,
    fits: bool,
    has_pitch: bool,
    pains: list[Pain],
    score: int,
    status: str,
    priority: str | None,
    reason: str,
) -> None:
    pitch = profile.find_pitch("document-intake") if has_pitch else None
    decision = decide(
        assessment(fits_profile=fits), pains=pains, pitch=pitch, score=score, profile=profile
    )
    assert (decision.status, decision.priority) == (status, priority)
    assert reason in decision.reason


@pytest.mark.parametrize(
    ("fits", "kept"),
    [([45, 70, 73], 1), ([73, 45, 70], 2), ([80, 60], 1), ([50], 0), ([70, 70, 20], 0)],
)
def test_the_middle_answer_is_kept_and_of_two_the_lower(fits: list[int], kept: int) -> None:
    assert middle_index(fits) == kept


@given(st.lists(st.integers(min_value=0, max_value=100), min_size=1, max_size=5))
def test_the_kept_fit_is_the_lower_median(fits: list[int]) -> None:
    assert fits[middle_index(fits)] == sorted(fits)[(len(fits) - 1) // 2]


def test_no_answers_leave_nothing_to_keep() -> None:
    with pytest.raises(ValueError, match="no answers"):
        middle_index([])
