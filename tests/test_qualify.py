from __future__ import annotations

import json
from urllib.parse import unquote

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lead_radar.contracts import (
    Assessment,
    Candidate,
    Dossier,
    Lessons,
    ModelPain,
    PageText,
    Pain,
    Profile,
    Signals,
)
from lead_radar.qualify import (
    LESSONS_TEMPLATE,
    LINK_WORDS,
    OPENER_MAX_CHARS,
    PROMPT_VERSION,
    AnswerError,
    Judged,
    WebsiteError,
    build_answer_schema,
    build_messages,
    check_opener,
    combine,
    contact_email,
    grade_for,
    ground_pains,
    is_reachable,
    judge_answer,
    keep_grade,
    missing_required_signal,
    normalize_quote,
    parse_answer,
    parse_website,
    prompt_version,
    quote_link,
    score_firm,
)
from lead_radar.signals import collapse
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


PAGE = PageText("https://f.ua/", "Первинні документи наші бухгалтери вносять їх у BAS вручну.")
BACKED = [{"pain": "manual entry", "evidence": "вносять їх у BAS вручну"}]


@pytest.mark.parametrize(
    ("changes", "holds", "why"),
    [
        (
            {"fits_profile": False, "firm_type": "a bakery"},
            False,
            "not the kind of firm (a bakery)",
        ),
        ({"pitch": "none"}, False, "none of the pitches fits"),
        ({"pains": []}, False, "no reason backed by a quote from the website"),
        (
            {"pains": [{"pain": "manual entry", "evidence": "BAS вручну"}]},
            False,
            "no reason backed",
        ),
        ({}, True, "Document intake: manual entry"),
    ],
)
def test_an_answer_holds_when_the_firm_fits_with_a_pitch_and_a_backed_reason(
    profile: Profile, changes: dict[str, object], holds: bool, why: str
) -> None:
    judged = judge_answer(
        assessment(**{"pains": BACKED, **changes}), texts=(PAGE,), reachable=True, profile=profile
    )
    assert judged.holds is holds
    assert why.replace("firm (", "firm the profile is for (") in judged.why


def test_a_judged_answer_keeps_the_backed_reasons_and_counts_the_rest(profile: Profile) -> None:
    pains = [*BACKED, {"pain": "slow replies", "evidence": "відповідаємо протягом трьох днів"}]
    judged = judge_answer(assessment(pains=pains), texts=(PAGE,), reachable=True, profile=profile)
    assert ([pain.text for pain in judged.pains], judged.unbacked) == (["manual entry"], 1)


def judged(score: int, *, holds: bool = True, why: str = "Document intake: manual entry") -> Judged:
    reason = why if holds else "not the kind of firm the profile is for (a bakery)"
    return Judged(assessment(), [PAIN] if holds else [], 0, None, score, holds, reason)


@pytest.mark.parametrize(
    ("scores", "status", "priority", "reason"),
    [
        ([59], "rejected", None, "score 59 is below 60"),
        ([60], "qualified", "C", "Document intake"),
        ([70], "qualified", "B", "Document intake"),
        ([80], "qualified", "A", "Document intake"),
    ],
)
def test_one_answer_is_graded_by_its_score(
    profile: Profile, scores: list[int], status: str, priority: str | None, reason: str
) -> None:
    verdict = combine([judged(score) for score in scores], profile=profile)
    assert (verdict.status, verdict.priority) == (status, priority)
    assert reason in verdict.reason


@pytest.mark.parametrize(
    ("scores", "score", "shown"),
    [
        ([45, 78, 75], 75, 2),
        ([78, 45, 75], 75, 2),
        ([85, 65], 65, 1),
        ([50], 50, 0),
        ([70, 70, 20], 70, 0),
    ],
)
def test_the_score_is_the_middle_one_and_of_two_the_lower(
    profile: Profile, scores: list[int], score: int, shown: int
) -> None:
    verdict = combine([judged(each) for each in scores], profile=profile)
    assert (verdict.score, verdict.shown) == (score, shown)


@given(st.lists(st.integers(min_value=0, max_value=100), min_size=1, max_size=5))
def test_the_score_is_the_lower_median_of_the_answers(scores: list[int]) -> None:
    from lead_radar.config import PROFILES_DIR, load_profile

    profile = load_profile(PROFILES_DIR / "automation-agency.yaml")
    verdict = combine([judged(score) for score in scores], profile=profile)
    assert verdict.score == sorted(scores)[(len(scores) - 1) // 2]


def test_one_answer_that_does_not_hold_does_not_decide(profile: Profile) -> None:
    verdict = combine([judged(69), judged(82, holds=False), judged(82)], profile=profile)
    assert (verdict.status, verdict.priority, verdict.score) == ("qualified", "A", 82)
    assert (verdict.shown, verdict.held) == (2, 2)


def test_most_answers_must_hold_and_the_rejection_says_why(profile: Profile) -> None:
    verdict = combine(
        [judged(85), judged(78, holds=False), judged(40, holds=False)], profile=profile
    )
    assert (verdict.status, verdict.score, verdict.held, verdict.shown) == ("rejected", 78, 1, 1)
    assert verdict.reason == "not the kind of firm the profile is for (a bakery)"
    of_two = combine([judged(90), judged(90, holds=False)], profile=profile)
    assert (of_two.status, of_two.held) == ("rejected", 1)


def test_no_answers_leave_nothing_to_decide(profile: Profile) -> None:
    with pytest.raises(ValueError, match="no answers"):
        combine([], profile=profile)


@pytest.mark.parametrize(
    ("previous", "score", "grade", "kept"),
    [
        (None, 82, "A", False),
        ("A", 82, "A", False),
        ("B", 84, "B", True),
        ("B", 85, "A", False),
        ("B", 65, "B", True),
        ("B", 64, "C", False),
        ("A", 75, "A", True),
        ("A", 74, "B", False),
        ("C", 74, "C", True),
        ("C", 75, "B", False),
        ("C", 90, "A", False),
    ],
)
def test_a_grade_is_kept_until_the_score_is_the_margin_past_its_band(
    profile: Profile, previous: str | None, score: int, grade: str, kept: bool
) -> None:
    # The profile's lines are at 70 and 80 with a margin of 5.
    assert keep_grade(previous, score, profile.scoring) == (grade, kept)  # type: ignore[arg-type]


def test_a_kept_grade_comes_back_from_the_whole_decision(profile: Profile) -> None:
    verdict = combine([judged(82)], profile=profile, previous="B")
    assert (verdict.priority, verdict.grade_kept) == ("B", True)


@given(st.integers(min_value=60, max_value=100))
def test_without_a_last_grade_the_grade_is_the_scores(score: int) -> None:
    from lead_radar.config import PROFILES_DIR, load_profile

    rules = load_profile(PROFILES_DIR / "automation-agency.yaml").scoring
    assert keep_grade(None, score, rules) == (grade_for(score, rules), False)


def test_lessons_are_added_to_the_system_prompt_and_change_nothing_else(profile: Profile) -> None:
    dossier = Dossier(
        candidate=make_candidate(),
        category_label="accounting firm",
        site_url="https://auditplus.com.ua/",
        texts=(PageText("https://auditplus.com.ua/", "Ми обробляємо документи."),),
        signals=signals(),
    )
    lessons = Lessons(3, ("A law firm: you qualified it.", "Quotes: copy them exactly."))
    base_system, base_user = build_messages(dossier, profile)
    system, user = build_messages(dossier, profile, lessons=lessons)
    block = LESSONS_TEMPLATE.format(
        items="- A law firm: you qualified it.\n- Quotes: copy them exactly."
    )
    assert block in system
    assert system.replace(block, "") == base_system
    assert user == base_user
    assert "Lessons" not in base_system
    assert (prompt_version(None), prompt_version(lessons)) == (PROMPT_VERSION, "qualify-v2+L3")
