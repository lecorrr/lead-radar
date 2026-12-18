"""The learning step end to end: a run of the rules baseline on the saved websites, a reviewer
that judges one kind of firm differently, and lesson sets that are tested on the firms their
lessons were not drawn from."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import timedelta

import pytest

from lead_radar.config import Settings
from lead_radar.contracts import (
    Dossier,
    Label,
    LearnRequest,
    Lesson,
    Lessons,
    ModelError,
    ModelReply,
    OutcomeIn,
    Profile,
    QualifyRequest,
    Unbacked,
)
from lead_radar.evaluation import load_cases
from lead_radar.learning import Learner
from lead_radar.learning_store import LearningStore
from lead_radar.lessons import (
    LANGUAGE_LESSON,
    QUOTE_LESSON,
    SHORT_QUOTE_LESSON,
    is_lesson_firm,
)
from lead_radar.llm import BaselineModel
from lead_radar.service import UnknownProfileError
from lead_radar.store import SqliteStore
from lead_radar.website import SiteReader
from tests.conftest import Clock, make_qualifier

pytestmark = pytest.mark.usefixtures("isolated")

PROFILE = "automation-agency"
ACCOUNTANT = "office=accountant"


class Reviewer:
    """The rules baseline, except that it finds the firms of `no_fit` kinds no fit, and fails
    on the sites of `fails_on`."""

    def __init__(self, *no_fit: str, fails_on: tuple[str, ...] = ()) -> None:
        self._no_fit = set(no_fit)
        self._fails_on = fails_on
        self.firms: list[str] = []
        self.lessons: list[Lessons | None] = []

    @property
    def name(self) -> str:
        return "fake:reviewer"

    @property
    def deterministic(self) -> bool:
        return True

    async def assess(
        self,
        dossier: Dossier,
        profile: Profile,
        problem: str | None = None,
        lessons: Lessons | None = None,
    ) -> ModelReply:
        self.firms.append(dossier.site_url)
        self.lessons.append(lessons)
        if any(site in dossier.site_url for site in self._fails_on):
            raise ModelError("the reviewer timed out")
        reply = await BaselineModel().assess(dossier, profile, problem)
        if dossier.candidate.category in self._no_fit:
            reply = replace(reply, text=no_fit(reply.text))
        return replace(reply, model=self.name, cost_usd=0.01)


class Pupil:
    """The rules baseline, which takes a lesson to heart: a firm of the kind a lesson names is
    no fit. With `overdoes`, any lesson makes every firm no fit."""

    def __init__(self, *, overdoes: bool = False) -> None:
        self._overdoes = overdoes
        self.lessons: list[Lessons | None] = []

    @property
    def name(self) -> str:
        return "fake:pupil"

    @property
    def deterministic(self) -> bool:
        return True

    async def assess(
        self,
        dossier: Dossier,
        profile: Profile,
        problem: str | None = None,
        lessons: Lessons | None = None,
    ) -> ModelReply:
        self.lessons.append(lessons)
        reply = await BaselineModel().assess(dossier, profile, problem)
        kinds = {item.split(":", 1)[0] for item in (lessons.items if lessons else ())}
        named = any(kind.endswith(f" {dossier.category_label}") for kind in kinds)
        if lessons is not None and (named or self._overdoes):
            reply = replace(reply, text=no_fit(reply.text))
        return replace(reply, model=self.name, cost_usd=0.001)


class Clipper:
    """The rules baseline with every quote cut to its first three words, as a model quoting a
    heading or the name of a service does, until it is given the lesson about short quotes."""

    def __init__(self) -> None:
        self.lessons: list[Lessons | None] = []

    @property
    def name(self) -> str:
        return "fake:clipper"

    @property
    def deterministic(self) -> bool:
        return True

    async def assess(
        self,
        dossier: Dossier,
        profile: Profile,
        problem: str | None = None,
        lessons: Lessons | None = None,
    ) -> ModelReply:
        self.lessons.append(lessons)
        reply = await BaselineModel().assess(dossier, profile, problem)
        if lessons is not None and SHORT_QUOTE_LESSON in lessons.items:
            return replace(reply, model=self.name)
        data = json.loads(reply.text)
        for pain in data["pains"]:
            pain["evidence"] = " ".join(pain["evidence"].split()[:3])
        return replace(reply, text=json.dumps(data, ensure_ascii=False), model=self.name)


class Fumbler(Pupil):
    """The pupil, whose first answer to a call breaks the schema when it is given lessons, as a
    model asked for a whole sentence that quotes a whole passage does; its retry is right."""

    async def assess(
        self,
        dossier: Dossier,
        profile: Profile,
        problem: str | None = None,
        lessons: Lessons | None = None,
    ) -> ModelReply:
        reply = await super().assess(dossier, profile, problem, lessons)
        if lessons is None or problem is not None:
            return reply
        return replace(reply, text=off_schema(reply.text))


class Mute(Pupil):
    """The pupil, whose every answer breaks the schema when it is given lessons."""

    async def assess(
        self,
        dossier: Dossier,
        profile: Profile,
        problem: str | None = None,
        lessons: Lessons | None = None,
    ) -> ModelReply:
        reply = await super().assess(dossier, profile, problem, lessons)
        return reply if lessons is None else replace(reply, text=off_schema(reply.text))


def off_schema(answer: str) -> str:
    data = json.loads(answer)
    del data["fit_score"]
    return json.dumps(data, ensure_ascii=False)


class Anglo:
    """The rules baseline with every reason written in English, as the model wrote some on
    Ukrainian sites, until it is given the lesson about the opener's language."""

    def __init__(self) -> None:
        self.lessons: list[Lessons | None] = []

    @property
    def name(self) -> str:
        return "fake:anglo"

    @property
    def deterministic(self) -> bool:
        return True

    async def assess(
        self,
        dossier: Dossier,
        profile: Profile,
        problem: str | None = None,
        lessons: Lessons | None = None,
    ) -> ModelReply:
        self.lessons.append(lessons)
        reply = await BaselineModel().assess(dossier, profile, problem)
        if lessons is not None and LANGUAGE_LESSON in lessons.items:
            return replace(reply, model=self.name)
        data = json.loads(reply.text)
        for pain in data["pains"]:
            pain["pain"] = "the site describes this work"
        return replace(reply, text=json.dumps(data, ensure_ascii=False), model=self.name)


def no_fit(answer: str) -> str:
    data = json.loads(answer)
    data.update(fits_profile=False, fit_score=30)
    return json.dumps(data, ensure_ascii=False)


@pytest.fixture
async def run(profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore) -> SqliteStore:
    """The automation-agency firms of the eval, checked once by the baseline in run n8n-1."""
    candidates = [
        case.candidate.model_dump(mode="json") for case in load_cases() if case.profile == PROFILE
    ]
    request = QualifyRequest.model_validate(
        {"profile": PROFILE, "run_id": "n8n-1", "candidates": candidates}
    )
    await make_qualifier(profiles, reader, store).qualify(request)
    return store


def learner(
    profiles: dict[str, Profile],
    store: SqliteStore,
    *,
    model: object | None = None,
    reviewer: object | None = None,
    review_limit: int = 10,
) -> Learner:
    settings = Settings(model_calls=1, review_limit=review_limit)
    return Learner(
        settings, profiles=profiles, store=store, model=model or Pupil(),  # type: ignore[arg-type]
        reviewer=reviewer, clock=Clock(),  # type: ignore[arg-type]
    )  # fmt: skip


def learn(run_id: str = "n8n-1", outcomes: list[tuple[str, str]] | None = None) -> LearnRequest:
    sent = None if outcomes is None else [OutcomeIn(key=k, stage=s) for k, s in outcomes]
    return LearnRequest(profile=PROFILE, run_id=run_id, outcomes=sent)


async def test_a_lesson_that_fixes_mistakes_on_other_firms_is_kept(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    reviewer = Reviewer(ACCOUNTANT)
    pupil = Pupil()
    report = await learner(profiles, run, model=pupil, reviewer=reviewer).learn(learn())
    # the ten firms the baseline judged on their pages, each reviewed alone and without lessons
    assert (report.reviewed, report.review_model, report.review_cost_usd) == (
        10,
        "fake:reviewer",
        0.1,
    )
    assert set(reviewer.lessons) == {None}
    # the two accounting firms the baseline qualified are the mistakes
    assert (report.references, report.agreed, report.false_leads, report.missed_leads) == (
        10,
        8,
        2,
        0,
    )
    assert report.lesson_status == "active"
    learning = LearningStore(run)
    in_use = learning.active_set(PROFILE)
    assert in_use is not None
    assert in_use.id == report.lesson_set
    # drawn from the lesson half only; auditplus.com.ua is in the test half
    assert [(lesson.source, lesson.key) for lesson in in_use.lessons] == [
        ("review", "buh-servis.kiev.ua")
    ]
    assert in_use.lessons[0].text.startswith("An accounting or audit firm: you qualified it")
    assert in_use.test is not None
    # six test firms with a reference; with the lesson the pupil gets auditplus.com.ua right
    assert (in_use.test.firms, in_use.test.mistakes_in_use, in_use.test.mistakes_new) == (6, 1, 0)
    assert report.test == in_use.test.why
    assert report.test_cost_usd == pytest.approx(0.012)
    assert run.active_lessons(PROFILE) == Lessons(in_use.id, (in_use.lessons[0].text,))
    assert report.text.startswith("<b>Lead radar learning</b> · automation-agency")


@pytest.mark.parametrize(
    ("model", "mistakes_new"),
    [
        # each of the six test firms: an answer that did not parse, then a right decision
        pytest.param(Fumbler(), 6, id="answers that break the schema"),
        # each: an answer that did not parse, twice, so no decision
        pytest.param(Mute(), 12, id="no decision at all"),
    ],
)
async def test_a_lesson_that_breaks_the_answers_is_not_used(
    profiles: dict[str, Profile], run: SqliteStore, model: Pupil, mistakes_new: int
) -> None:
    # the lesson fixes the decision about auditplus.com.ua, as in the test above, but costs
    # answers that do not parse
    report = await learner(profiles, run, model=model, reviewer=Reviewer(ACCOUNTANT)).learn(learn())
    assert report.lesson_status == "not kept"
    [tried] = LearningStore(run).lesson_sets(PROFILE)
    assert tried.test is not None
    assert (tried.test.firms, tried.test.mistakes_in_use, tried.test.mistakes_new) == (
        6,
        1,
        mistakes_new,
    )
    assert run.active_lessons(PROFILE) is None


async def test_reasons_dropped_for_short_quotes_teach_the_lesson_about_short_quotes(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    candidates = [
        case.candidate.model_dump(mode="json") for case in load_cases() if case.profile == PROFILE
    ]
    request = QualifyRequest.model_validate(
        {"profile": PROFILE, "run_id": "n8n-1", "candidates": candidates}
    )
    clipper = Clipper()
    await make_qualifier(profiles, reader, store, model=clipper).qualify(request)

    report = await learner(profiles, store, model=clipper, reviewer=Reviewer()).learn(learn())

    assert report.dropped_quotes > 0
    assert report.dropped_reasons == Unbacked(too_short=report.dropped_reasons.too_short)
    assert "quote(s) under 4 words" in report.text
    [drawn] = LearningStore(store).lesson_sets(PROFILE)
    checks = [lesson.text for lesson in drawn.lessons if lesson.source == "check"]
    assert checks == [SHORT_QUOTE_LESSON]  # not the lesson about copying exactly
    # given the lesson, the clipper quotes in full again and the test firms keep their reasons
    assert report.lesson_status == "active"
    assert drawn.test is not None
    assert drawn.test.mistakes_new < drawn.test.mistakes_in_use


def put_in_use(store: SqliteStore, *texts: str) -> None:
    """A set of check lessons in use, as an earlier learning step left it."""
    lessons = [Lesson(text, "check") for text in texts]
    LearningStore(store).save_lesson_set(
        PROFILE, "n8n-0", lessons, status="active", test=None, now=Clock()()
    )


async def test_a_new_set_keeps_the_check_lessons_of_the_set_in_use(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    # the lesson about short quotes works: this run dropped no reason, so the run alone calls
    # for no check lesson, and the reviewer finds a mistake to draw a lesson from
    put_in_use(run, SHORT_QUOTE_LESSON)
    report = await learner(profiles, run, reviewer=Reviewer(ACCOUNTANT)).learn(learn())
    assert report.dropped_quotes == 0
    assert report.lesson_status == "active"
    in_use = LearningStore(run).active_set(PROFILE)
    assert in_use is not None
    assert [(lesson.source, lesson.key) for lesson in in_use.lessons] == [
        ("check", None),
        ("review", "buh-servis.kiev.ua"),
    ]
    assert in_use.lessons[0].text == SHORT_QUOTE_LESSON


async def test_a_run_that_calls_for_nothing_new_leaves_the_set_in_use(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    put_in_use(run, SHORT_QUOTE_LESSON, QUOTE_LESSON)
    report = await learner(profiles, run, reviewer=Reviewer()).learn(learn())
    assert (report.lesson_set, report.test_cost_usd) == (None, 0.0)
    [in_use] = LearningStore(run).lesson_sets(PROFILE)
    assert [lesson.text for lesson in in_use.lessons] == [SHORT_QUOTE_LESSON, QUOTE_LESSON]


async def test_reasons_not_in_the_openers_language_teach_the_lesson_about_it(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    candidates = [
        case.candidate.model_dump(mode="json") for case in load_cases() if case.profile == PROFILE
    ]
    request = QualifyRequest.model_validate(
        {"profile": PROFILE, "run_id": "n8n-1", "candidates": candidates}
    )
    anglo = Anglo()
    await make_qualifier(profiles, reader, store, model=anglo).qualify(request)

    report = await learner(profiles, store, model=anglo, reviewer=Reviewer()).learn(learn())

    english = [
        check for check in store.checks_of("n8n-1") if check.result.reasons_in_other_language
    ]
    assert report.other_language_firms == len(english) > 0
    assert f"{len(english)} firm(s) with a reason not in the opener's language" in report.text
    [drawn] = LearningStore(store).lesson_sets(PROFILE)
    assert [lesson.text for lesson in drawn.lessons if lesson.source == "check"] == [
        LANGUAGE_LESSON
    ]
    # given the lesson, the model writes its reasons in the opener's language on the test firms
    assert report.lesson_status == "active"
    assert drawn.test is not None
    assert drawn.test.mistakes_new < drawn.test.mistakes_in_use


async def test_a_run_stored_before_the_language_check_is_not_counted_for_it(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    for check in run.checks_of("n8n-1"):
        older = check.result.model_copy(update={"reasons_in_other_language": None})
        run.save(older, profile=check.profile, run_id="n8n-1", recheck_after=Clock()())
    report = await learner(profiles, run, reviewer=Reviewer()).learn(learn())
    assert report.other_language_firms is None
    assert "opener's language" not in report.text


async def test_reasons_dropped_before_their_cause_was_recorded_get_no_quote_lesson(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    # two firms of the run as 0.6.2 stored them: the count of reasons dropped, without why
    for check in run.checks_of("n8n-1")[:2]:
        older = check.result.model_copy(update={"unbacked": 3, "unbacked_by": None})
        run.save(older, profile=check.profile, run_id="n8n-1", recheck_after=Clock()())
    report = await learner(profiles, run, reviewer=Reviewer()).learn(learn())
    assert (report.dropped_quotes, report.dropped_unrecorded) == (2, 6)
    assert report.dropped_reasons == Unbacked()
    assert "6 checked before 0.6.3, why not recorded" in report.text
    for drawn in LearningStore(run).lesson_sets(PROFILE):
        assert not [lesson for lesson in drawn.lessons if lesson.source == "check"]


async def test_a_lesson_that_makes_more_mistakes_is_not_used(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    model = learner(profiles, run, model=Pupil(overdoes=True), reviewer=Reviewer(ACCOUNTANT))
    report = await model.learn(learn())
    assert report.lesson_status == "not kept"
    assert LearningStore(run).active_set(PROFILE) is None
    assert run.active_lessons(PROFILE) is None
    [refused] = LearningStore(run).lesson_sets(PROFILE)
    assert refused.test is not None
    assert refused.test.mistakes_new > refused.test.mistakes_in_use


async def test_a_lesson_waits_when_too_few_firms_can_test_it(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    labels = [
        Label(PROFILE, "buh-servis.kiev.ua", "n8n-1", is_lead=False, note="", labelled_at=Clock()())
    ]
    run.save_labels(labels, cleared=[])
    report = await learner(profiles, run, reviewer=None).learn(learn())
    assert (report.reviewed, report.review_model, report.references) == (0, None, 1)
    assert report.lesson_status == "pending"
    assert report.test is not None
    assert "a test needs 5" in report.test
    assert LearningStore(run).active_set(PROFILE) is None


async def test_the_agencys_outcomes_outrank_the_reviewer(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    outcomes = [("auditplus.com.ua", "Meeting"), ("buh-servis.kiev.ua", "Meeting")]
    report = await learner(profiles, run, reviewer=Reviewer(ACCOUNTANT)).learn(
        learn(outcomes=outcomes)
    )
    # the agency met both accounting firms, so the baseline was right about them
    assert (report.outcomes, report.agreed, report.false_leads) == (2, 10, 0)
    assert report.lesson_set is None
    assert [outcome.key for outcome in LearningStore(run).outcomes(PROFILE)] == [
        "auditplus.com.ua",
        "buh-servis.kiev.ua",
    ]


async def test_a_firm_is_reviewed_once_and_the_limit_holds(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    reviewer = Reviewer()
    first = await learner(profiles, run, reviewer=reviewer, review_limit=4).learn(learn())
    second = await learner(profiles, run, reviewer=reviewer, review_limit=4).learn(learn())
    third = await learner(profiles, run, reviewer=reviewer, review_limit=4).learn(learn())
    assert (first.reviewed, second.reviewed, third.reviewed) == (4, 4, 2)
    assert len(set(reviewer.firms)) == 10
    assert third.agreed == 10


async def test_no_outcomes_sent_leaves_the_stored_ones(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    await learner(profiles, run).learn(learn(outcomes=[("auditplus.com.ua", "Not a fit")]))
    report = await learner(profiles, run).learn(learn())
    assert report.outcomes is None
    assert [outcome.stage for outcome in LearningStore(run).outcomes(PROFILE)] == ["Not a fit"]


async def test_the_same_lessons_are_not_tried_twice_while_nothing_changed(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    model = learner(profiles, run, model=Pupil(overdoes=True), reviewer=Reviewer(ACCOUNTANT))
    await model.learn(learn())
    again = await model.learn(learn())
    assert (again.lesson_set, again.test_cost_usd) == (None, 0.0)
    assert len(LearningStore(run).lesson_sets(PROFILE)) == 1


async def test_learning_about_an_unknown_profile_is_refused(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    with pytest.raises(UnknownProfileError, match="no profile named 'nope'"):
        await learner(profiles, run).learn(LearnRequest(profile="nope", run_id="n8n-1"))


def test_the_eval_firms_fall_on_both_sides_of_the_split() -> None:
    keys = {
        "auditplus.com.ua": False,
        "buh-servis.kiev.ua": True,
        "lexpartners.ua": False,
        "taxbridge.com.ua": True,
    }
    assert {key: is_lesson_firm(key) for key in keys} == keys


async def test_a_learning_run_ignores_runs_of_other_profiles(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    other = LearnRequest(profile="recruiting-agency", run_id="n8n-1")
    report = await learner(profiles, run, reviewer=Reviewer()).learn(other)
    assert (report.reviewed, report.references) == (0, 0)
    assert report.text.splitlines()[1] == "No firm of this run has a reference to compare with yet."


async def test_an_outcome_compares_with_the_firms_latest_decision(
    profiles: dict[str, Profile], reader: SiteReader, run: SqliteStore
) -> None:
    # a later run of the same firm: the outcome is set against that decision
    later = Clock(Clock()() + timedelta(days=100))  # past the 90-day recheck
    candidate = next(
        case.candidate for case in load_cases() if case.candidate.website == "smartflow.com.ua"
    )
    request = QualifyRequest.model_validate(
        {"profile": PROFILE, "run_id": "n8n-2", "candidates": [candidate.model_dump(mode="json")]}
    )
    await make_qualifier(profiles, reader, run, clock=later).qualify(request)
    report = await learner(profiles, run).learn(learn("n8n-2", [("smartflow.com.ua", "Meeting")]))
    assert (report.references, report.missed_leads) == (1, 1)


async def test_lessons_a_person_turned_off_are_not_used_again(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    model = learner(profiles, run, reviewer=Reviewer(ACCOUNTANT))
    assert (await model.learn(learn())).lesson_status == "active"
    assert LearningStore(run).turn_off(PROFILE) is not None
    run.suppress("smartflow.com.ua", note="", now=Clock()())  # a test firm fewer: a new test
    again = await model.learn(learn())
    assert (again.lesson_set, again.test_cost_usd) == (None, 0.0)
    assert run.active_lessons(PROFILE) is None


async def test_a_request_sent_again_waits_for_the_first_and_finds_the_work_done(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    reviewer = Reviewer(ACCOUNTANT)
    model = learner(profiles, run, reviewer=reviewer)
    first, second = await asyncio.gather(model.learn(learn()), model.learn(learn()))
    assert (first.reviewed, second.reviewed) == (10, 0)
    assert len(reviewer.firms) == 10
    assert (first.lesson_status, second.lesson_set) == ("active", None)


async def test_a_firm_the_reviewer_could_not_judge_is_not_a_review(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    reviewer = Reviewer(fails_on=("auditplus.com.ua",))
    report = await learner(profiles, run, reviewer=reviewer).learn(learn())
    assert (report.reviewed, report.review_failures, report.references) == (9, 1, 9)
    assert "auditplus.com.ua" not in {each.key for each in LearningStore(run).reviews(PROFILE)}
    assert "The reviewer could not judge 1 firm(s)" in report.text
    # it gets its chance when lead-radar learns from this run again
    again = await learner(profiles, run, reviewer=Reviewer()).learn(learn())
    assert (again.reviewed, again.review_failures) == (1, 0)


async def test_a_firm_on_the_do_not_contact_list_keeps_no_stage(
    profiles: dict[str, Profile], run: SqliteStore
) -> None:
    run.suppress("buh-servis.kiev.ua", note="asked", now=Clock()())
    outcomes = [("buh-servis.kiev.ua", "Not a fit"), ("auditplus.com.ua", "Meeting")]
    report = await learner(profiles, run).learn(learn(outcomes=outcomes))
    assert report.outcomes == 1
    assert [outcome.key for outcome in LearningStore(run).outcomes(PROFILE)] == ["auditplus.com.ua"]
