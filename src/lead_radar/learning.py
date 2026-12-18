"""The learning step after a run. The outcomes n8n read from Airtable are stored, a stronger model
reviews the run's unsure firms on their saved pages, and the run's decisions are set against the
references. A lesson set is then drawn from the mistakes, and a test decides whether the model
gets it. lessons.py makes every decision; this module reads the records and runs the models.

Every model run here goes through the real Qualifier, with SavedSites in place of the internet
and an empty in-memory database, so nothing counts as checked recently and the reviewer and the
tests decide from the pages alone.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from lead_radar.config import Settings
from lead_radar.contracts import (
    LeadResult,
    LearnReport,
    LearnRequest,
    Lesson,
    LessonSet,
    LessonSetStatus,
    LessonTest,
    Profile,
    Review,
    Snapshot,
    Unbacked,
)
from lead_radar.learning_store import LearningStore
from lead_radar.lessons import (
    MIN_TEST_FIRMS,
    Reference,
    check_lessons,
    count_test_mistakes,
    draw_lessons,
    is_lesson_firm,
    judge_test,
    learning_note,
    merge_check_lessons,
    mistakes,
    references,
    tally,
    too_few_to_test,
    unsure_first,
)
from lead_radar.service import Model, Qualifier, UnknownProfileError, qualify_in_batches
from lead_radar.store import SqliteStore
from lead_radar.website import SavedSites

log = logging.getLogger(__name__)

# A reviewer that reasons at length needs longer per firm than a run allows.
REVIEW_FIRM_TIMEOUT_S = 300.0
TEST_FIRM_LIMIT = 30  # the newest firms with a reference, so a test stays cheap


@dataclass(frozen=True, slots=True)
class _OnPages:
    """Firms judged on their saved pages: the decisions in the order the pages were given, each
    firm's cost, and the firms with an answer that did not parse."""

    results: list[LeadResult]
    costs: dict[str, float]
    unparsed: frozenset[str]


class Learner:
    def __init__(
        self,
        settings: Settings,
        *,
        profiles: Mapping[str, Profile],
        store: SqliteStore,
        model: Model,
        reviewer: Model | None,
        clock: Callable[[], datetime],
    ) -> None:
        self._settings = settings
        self._profiles = dict(profiles)
        self._store = store
        self._records = LearningStore(store)
        self._model = model
        self._reviewer = reviewer
        self._clock = clock
        # One learning step at a time: a request retried while the first still runs waits for
        # it, and then finds the firms reviewed and the lesson set tried.
        self._lock = asyncio.Lock()

    @property
    def reviewer_name(self) -> str | None:
        return None if self._reviewer is None else self._reviewer.name

    async def learn(self, request: LearnRequest) -> LearnReport:
        profile = self._profiles.get(request.profile)
        if profile is None:
            raise UnknownProfileError(f"no profile named {request.profile!r}")
        async with self._lock:
            return await self._learn(profile, request)

    async def _learn(self, profile: Profile, request: LearnRequest) -> LearnReport:
        now = self._clock()
        stored: int | None = None
        if request.outcomes is not None:
            # a firm on the do-not-contact list keeps its Airtable row until a person deletes
            # it; nothing about it is stored here
            stages = [
                (outcome.key, outcome.stage)
                for outcome in request.outcomes
                if not self._store.is_suppressed(outcome.key)
            ]
            self._records.replace_outcomes(profile.name, stages, now=now)
            stored = len(stages)
        decided = [
            check.result
            for check in self._store.checks_of(request.run_id)
            if check.profile == profile.name
        ]
        reviewed, failures, review_cost = await self._review(profile, request.run_id, decided)
        found = self._references(profile)
        counted = tally(decided, found)
        answers, invalid = self._store.answer_counts(request.run_id)
        judged = [decision for decision in decided if decision.model_scores]
        dropped = sum(1 for decision in judged if decision.unbacked > 0)
        recorded = [decision.unbacked_by for decision in judged if decision.unbacked_by is not None]
        dropped_reasons = sum(recorded, Unbacked())
        unrecorded = sum(decision.unbacked for decision in judged if decision.unbacked_by is None)
        languages = [
            decision.reasons_in_other_language
            for decision in judged
            if decision.reasons_in_other_language is not None
        ]
        other_language = sum(1 for count in languages if count) if languages else None
        checks = check_lessons(
            firms=len(judged),
            dropped_firms=dropped,
            dropped=dropped_reasons,
            answers=answers,
            invalid=invalid,
            other_language_firms=other_language,
        )
        active = self._records.active_set(profile.name)
        in_use = () if active is None else active.lessons
        drawn = draw_lessons(
            mistakes(self._decisions(profile, found)), checks=merge_check_lessons(checks, in_use)
        )
        new_set, test_cost = await self._consider(
            profile, request.run_id, drawn, found, now, in_use=in_use
        )
        report = LearnReport(
            run_id=request.run_id,
            profile=profile.name,
            reviewed=reviewed,
            review_failures=failures,
            review_model=self.reviewer_name,
            review_cost_usd=round(review_cost, 6),
            outcomes=stored,
            references=counted.references,
            agreed=counted.agreed,
            false_leads=counted.false_leads,
            missed_leads=counted.missed_leads,
            dropped_quotes=dropped,
            dropped_reasons=dropped_reasons,
            dropped_unrecorded=unrecorded,
            invalid_answers=invalid,
            other_language_firms=other_language,
            lesson_set=None if new_set is None else new_set.id,
            lesson_status=None if new_set is None else new_set.status,
            test=None if new_set is None or new_set.test is None else new_set.test.why,
            test_cost_usd=round(test_cost, 6),
            text="",
        )
        report = report.model_copy(update={"text": learning_note(report)})
        log.info(
            "learned run_id=%s profile=%s reviewed=%d references=%d agreed=%d lesson_set=%s "
            "status=%s",
            report.run_id, report.profile, report.reviewed, report.references, report.agreed,
            report.lesson_set, report.lesson_status,
        )  # fmt: skip
        return report

    async def _review(
        self, profile: Profile, run_id: str, decided: Sequence[LeadResult]
    ) -> tuple[int, int, float]:
        """Have the reviewer judge the run's unsure firms again: how many it decided, how many
        it could not (its calls failed; nothing is stored, so they are not counted as reviewed),
        and what it cost. A firm a person labelled, or one reviewed before, is left alone: the
        budget goes to firms without a reference."""
        if self._reviewer is None or self._settings.review_limit == 0:
            return 0, 0, 0.0
        done = {review.key for review in self._records.reviews(profile.name)}
        done |= {label.key for label in self._store.labels() if label.profile == profile.name}
        pages: dict[str, Snapshot] = {}
        for decision in decided:
            snapshot = self._store.snapshot(run_id, profile.name, decision.key)
            if snapshot is not None and decision.key not in done:
                pages[decision.key] = snapshot
        keys = unsure_first(
            [decision for decision in decided if decision.key in pages],
            qualify_at=profile.scoring.qualify_at,
            limit=self._settings.review_limit,
            seed=run_id,
        )
        if not keys:
            return 0, 0, 0.0
        chosen = [pages[key] for key in keys]
        judged = await self._judge_on_pages(
            profile,
            chosen,
            model=self._reviewer,
            lessons=(),
            calls=1,
            firm_timeout_s=REVIEW_FIRM_TIMEOUT_S,
        )
        now = self._clock()
        decided_by_reviewer = 0
        for snapshot, result in zip(chosen, judged.results, strict=True):
            if result.status == "skipped":
                log.warning("review key=%s gave no decision: %s", snapshot.key, result.reason)
                continue
            self._records.save_review(
                Review(
                    run_id=run_id,
                    profile=profile.name,
                    key=snapshot.key,
                    model=self._reviewer.name,
                    result=result,
                    cost_usd=judged.costs[snapshot.key],
                    reviewed_at=now,
                )
            )
            decided_by_reviewer += 1
        return decided_by_reviewer, len(chosen) - decided_by_reviewer, sum(judged.costs.values())

    def _references(self, profile: Profile) -> dict[str, Reference]:
        return references(
            (label for label in self._store.labels() if label.profile == profile.name),
            self._records.outcomes(profile.name),
            self._records.reviews(profile.name),
        )

    def _decisions(
        self, profile: Profile, found: Mapping[str, Reference]
    ) -> list[tuple[LeadResult, Reference]]:
        """Each reference with the decision made on the same pages: of the run it was given on,
        or the firm's latest decision for an outcome."""
        pairs = []
        for key, reference in found.items():
            if reference.run_id is not None:
                decision = self._store.check(reference.run_id, profile.name, key)
            else:
                stored = self._store.find(profile.name, key)
                decision = None if stored is None else stored.result
            if decision is not None:
                pairs.append((decision, reference))
        return pairs

    def _pages(self, profile: Profile, reference: Reference) -> Snapshot | None:
        if reference.run_id is not None:
            return self._store.snapshot(reference.run_id, profile.name, reference.key)
        return self._store.latest_snapshot(profile.name, reference.key)

    async def _consider(
        self,
        profile: Profile,
        run_id: str,
        drawn: Sequence[Lesson],
        found: Mapping[str, Reference],
        now: datetime,
        *,
        in_use: Sequence[Lesson],
    ) -> tuple[LessonSet | None, float]:
        """Test a new lesson set against the one in use and store it with the outcome; None
        when there is nothing new to try. Also what the test cost.

        Nothing is new when the lessons are those in use, when a person turned these lessons
        off, or when the latest set had these lessons and as many firms to test them on."""
        earlier = self._records.lesson_sets(profile.name)
        texts = _texts(drawn)
        if not drawn or texts == _texts(in_use):
            return None, 0.0
        if any(each.status == "off" and _texts(each.lessons) == texts for each in earlier):
            return None, 0.0
        tests: list[tuple[Snapshot, Reference]] = []
        for key, reference in found.items():
            pages = None if is_lesson_firm(key) else self._pages(profile, reference)
            if pages is not None:
                tests.append((pages, reference))
        tests = sorted(tests, key=lambda pair: pair[0].saved_at, reverse=True)[:TEST_FIRM_LIMIT]
        latest = earlier[0] if earlier else None
        if (
            latest is not None
            and _texts(latest.lessons) == texts
            and latest.test is not None
            and latest.test.firms == len(tests)
        ):
            return None, 0.0
        cost = 0.0
        test: LessonTest
        status: LessonSetStatus
        if len(tests) < MIN_TEST_FIRMS:
            test, status = too_few_to_test(len(tests)), "pending"
        else:
            counts = []
            for lessons in (in_use, tuple(drawn)):
                judged = await self._judge_on_pages(
                    profile,
                    [pages for pages, _ in tests],
                    model=self._model,
                    lessons=lessons,
                    calls=self._settings.model_calls,
                    firm_timeout_s=self._settings.firm_timeout_s,
                )
                cost += sum(judged.costs.values())
                pairs = zip(judged.results, (reference for _, reference in tests), strict=True)
                counts.append(count_test_mistakes(pairs, unparsed=judged.unparsed))
            test = judge_test(firms=len(tests), mistakes_in_use=counts[0], mistakes_new=counts[1])
            status = "active" if test.kept else "not kept"
        saved = self._records.save_lesson_set(
            profile.name, run_id, drawn, status=status, test=test, now=now
        )
        return saved, cost

    async def _judge_on_pages(
        self,
        profile: Profile,
        snapshots: Sequence[Snapshot],
        *,
        model: Model,
        lessons: Sequence[Lesson],
        calls: int,
        firm_timeout_s: float,
    ) -> _OnPages:
        """Decisions about firms on their saved pages, with the lessons given and nothing else
        from before."""
        run_id = "learning"
        store = SqliteStore.open(":memory:")
        try:
            if lessons:
                LearningStore(store).save_lesson_set(
                    profile.name, run_id, lessons, status="active", test=None, now=self._clock()
                )
            qualifier = Qualifier(
                profiles={profile.name: profile},
                website=SavedSites(snapshots),
                model=model,
                store=store,
                clock=self._clock,
                concurrency=self._settings.concurrency,
                firm_timeout_s=firm_timeout_s,
                model_calls=calls,
            )
            candidates = [snapshot.candidate for snapshot in snapshots]
            results = await qualify_in_batches(qualifier.qualify, profile.name, candidates, run_id)
            costs = {
                snapshot.key: store.run_cost(run_id, snapshot.key)[2] for snapshot in snapshots
            }
            unparsed = frozenset(
                call.key for call in store.calls_of(run_id) if call.outcome == "invalid"
            )
        finally:
            store.close()
        return _OnPages(results, costs, unparsed)


def _texts(lessons: Sequence[Lesson]) -> list[str]:
    return [lesson.text for lesson in lessons]
