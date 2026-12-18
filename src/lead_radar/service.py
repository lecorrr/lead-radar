"""Qualifies a batch of candidate firms: one LeadResult per candidate, in the order given.

Per firm: skip what was checked recently, is on the do-not-contact list or has no website; read
the website and keep its pages; let code find the signals; ask the model a few times at once;
judge each answer by what survives the checks; decide from all of them; store. Firms run
concurrently up to a limit, each within a deadline. A retried batch of the same run gets the
stored results back instead of a second check.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from lead_radar.contracts import (
    MAX_BATCH,
    Assessment,
    Candidate,
    Dossier,
    LeadResult,
    Lessons,
    ModelError,
    ModelReply,
    PageText,
    Priority,
    Profile,
    QualifyRequest,
    QualifyResponse,
    RunCounts,
    Signals,
    Site,
    SiteError,
    Snapshot,
    Status,
    Unbacked,
)
from lead_radar.qualify import (
    ANSWER_ATTEMPTS,
    AnswerError,
    WebsiteError,
    check_opener,
    combine,
    contact_email,
    contact_phone,
    is_reachable,
    judge_answer,
    missing_required_signal,
    parse_answer,
    parse_website,
)
from lead_radar.quotes import unbacked_flag
from lead_radar.signals import page_text, parse_page, read_signals, site_key
from lead_radar.store import CallOutcome, ModelCall, StoredFirm

log = logging.getLogger(__name__)


class Website(Protocol):
    async def read(self, url: str, *, languages: Sequence[str] = ()) -> Site:
        """The site's pages; `languages` are the versions to ask for, the first preferred."""
        ...


class Model(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def deterministic(self) -> bool:
        """Whether the same prompt always gets the same answer; such a model is asked once."""
        ...

    async def assess(
        self,
        dossier: Dossier,
        profile: Profile,
        problem: str | None = None,
        lessons: Lessons | None = None,
    ) -> ModelReply: ...


class Store(Protocol):
    def find(self, profile: str, key: str) -> StoredFirm | None: ...

    def save(
        self, result: LeadResult, *, profile: str, run_id: str, recheck_after: datetime
    ) -> None: ...

    def is_suppressed(self, *keys: str) -> bool: ...

    def record_call(self, call: ModelCall) -> None: ...

    def save_snapshot(self, snapshot: Snapshot) -> None: ...

    def active_lessons(self, profile: str) -> Lessons | None: ...


class UnknownProfileError(LookupError):
    pass


class _UnansweredError(Exception):
    """The model gave no usable answer; the firm is tried again on the next run."""


_SITE_REASONS = {
    "robots": "the site's robots.txt asks robots not to read it",
    "blocked": "the website was not read: {error}",
    "not_html": "the home page is not a web page ({error})",
    "unreachable": "website unreachable: {error}",
}


@dataclass(frozen=True, slots=True)
class _Firm:
    """One candidate being worked on, with what every result about it repeats."""

    run_id: str
    profile: Profile
    candidate: Candidate
    key: str
    now: datetime
    lessons: Lessons | None = None  # what the model is shown from earlier mistakes

    def result(self, status: Status, reason: str, **fields: object) -> LeadResult:
        candidate = self.candidate
        return LeadResult.model_validate(
            {
                "key": self.key,
                "source_id": candidate.source_id,
                "name": candidate.name,
                "category": candidate.category,
                "category_label": self.profile.category_label(candidate.category),
                "status": status,
                "reason": reason,
                "city": candidate.city,
                "source_url": candidate.source_url,
                "website": candidate.website,
                "checked_at": self.now,
                **fields,
            }
        )


class Qualifier:
    def __init__(
        self,
        *,
        profiles: Mapping[str, Profile],
        website: Website,
        model: Model,
        store: Store,
        clock: Callable[[], datetime],
        concurrency: int = 4,
        firm_timeout_s: float = 90.0,
        model_calls: int = 1,
    ) -> None:
        if concurrency < 1:
            raise ValueError("concurrency must be at least 1")
        if model_calls < 1:
            raise ValueError("model_calls must be at least 1")
        self._profiles = dict(profiles)
        self._website = website
        self._model = model
        self._store = store
        self._clock = clock
        self._semaphore = asyncio.Semaphore(concurrency)
        self._firm_timeout_s = firm_timeout_s
        self._model_calls = model_calls

    @property
    def model_name(self) -> str:
        return self._model.name

    def profile(self, name: str) -> Profile:
        try:
            return self._profiles[name]
        except KeyError:
            raise UnknownProfileError(f"no profile named {name!r}") from None

    async def qualify(self, request: QualifyRequest) -> QualifyResponse:
        profile = self.profile(request.profile)
        started = time.perf_counter()
        lessons = self._store.active_lessons(profile.name)  # read once a batch
        firms = [
            self._firm(request.run_id, profile, candidate, lessons)
            for candidate in request.candidates
        ]
        first_of_key: dict[str, _Firm] = {}
        async with asyncio.TaskGroup() as group:
            tasks: list[asyncio.Task[LeadResult]] = []
            for firm in firms:
                earlier = first_of_key.setdefault(firm.key, firm)
                if earlier is firm:
                    tasks.append(group.create_task(self._limited(firm)))
                else:
                    tasks.append(group.create_task(_same_site(firm, earlier)))
        results = [task.result() for task in tasks]
        counts = _count(results)
        log.info(
            "qualified run_id=%s profile=%s firms=%d qualified=%d rejected=%d skipped=%d "
            "seconds=%.1f",
            request.run_id, profile.name, len(results), counts.qualified, counts.rejected,
            counts.skipped, time.perf_counter() - started,
        )  # fmt: skip
        return QualifyResponse(
            run_id=request.run_id, profile=profile.name, counts=counts, results=results
        )

    def _firm(
        self, run_id: str, profile: Profile, candidate: Candidate, lessons: Lessons | None
    ) -> _Firm:
        key = f"{candidate.source}:{candidate.source_id}"
        if candidate.website:
            with contextlib.suppress(WebsiteError):  # _check_one says why; the key stays
                key = site_key(parse_website(candidate.website))
        return _Firm(run_id, profile, candidate, key, self._clock(), lessons)

    async def _limited(self, firm: _Firm) -> LeadResult:
        async with self._semaphore:
            return _logged(await self._check_one(firm))

    async def _check_one(self, firm: _Firm) -> LeadResult:
        candidate = firm.candidate
        if not candidate.website:
            return firm.result("skipped", "no website on the map")
        try:
            url = parse_website(candidate.website)
        except WebsiteError as error:
            return self._rejected_unread(firm, f"the website address is not usable: {error}")
        early = self._early_answer(firm)
        if early is not None:
            return early
        try:
            async with asyncio.timeout(self._firm_timeout_s):
                return await self._read_and_assess(firm, url)
        except TimeoutError:
            reason = f"took longer than {self._firm_timeout_s:.0f} s; it will be tried next run"
            return firm.result("skipped", reason)

    def _early_answer(self, firm: _Firm) -> LeadResult | None:
        """A result that needs neither the website nor the model, or None to go on."""
        if self._store.is_suppressed(firm.key):
            return firm.result("skipped", "on the do-not-contact list")
        from_store = self._stored_answer(firm)
        if from_store is not None:
            return from_store
        if firm.candidate.brand and firm.profile.exclude_chains:
            return self._rejected_unread(firm, f"part of a chain ({firm.candidate.brand})")
        if firm.profile.category_label(firm.candidate.category) is None:
            return self._rejected_unread(firm, f"{firm.candidate.category} is not in the profile")
        return None

    def _rejected_unread(self, firm: _Firm, reason: str) -> LeadResult:
        """A rejection made without the website or the model. It is stored, so the run's review
        lists it, but made again next run: it rests on the profile and the map, which change."""
        return self._save(firm, firm.result("rejected", reason), days=0)

    def _stored_answer(self, firm: _Firm) -> LeadResult | None:
        stored = self._store.find(firm.profile.name, firm.key)
        if stored is None:
            return None
        if stored.run_id == firm.run_id:
            if stored.source_id == firm.candidate.source_id:
                return stored.result  # a retried batch: the same answer, not a second check
            return firm.result("skipped", "same website as a firm already checked in this run")
        if stored.recheck_after > firm.now:
            reason = (
                f"checked on {stored.checked_at:%Y-%m-%d}; "
                f"next check after {stored.recheck_after:%Y-%m-%d}"
            )
            return firm.result("skipped", reason)
        return None

    async def _read_and_assess(self, firm: _Firm, url: str) -> LeadResult:
        profile = firm.profile
        try:
            site = await self._website.read(url, languages=tuple(profile.opener_fallback))
        except SiteError as error:
            reason = _SITE_REASONS[error.kind].format(error=error)
            result = firm.result("rejected", reason, site_error=error.kind)
            return self._save(firm, result, days=profile.recheck_unreachable_after_days)
        if site.key != firm.key and self._store.is_suppressed(site.key):
            return firm.result("skipped", f"on the do-not-contact list (as {site.key})")
        self._keep_pages(firm, site)
        views = [parse_page(page) for page in site.pages]
        texts = tuple(page_text(view) for view in views)
        signals = read_signals(views)
        reachable = is_reachable(firm.candidate, signals)
        missing = missing_required_signal(profile, signals, reachable=reachable)
        if missing is not None:
            result = firm.result("rejected", missing, website=site.url, signals=signals)
            return self._save(firm, result, days=profile.recheck_after_days)
        dossier = Dossier(
            candidate=firm.candidate,
            category_label=profile.category_label(firm.candidate.category) or "firm",
            site_url=site.url,
            texts=texts,
            signals=signals,
        )
        try:
            answers = await self._assess_all(firm, dossier)
        except _UnansweredError as error:
            return firm.result("skipped", str(error), website=site.url, signals=signals)
        result = self._judge(
            firm, site, texts=texts, signals=signals, answers=answers, reachable=reachable
        )
        return self._save(firm, result, days=profile.recheck_after_days)

    def _keep_pages(self, firm: _Firm, site: Site) -> None:
        """Save the pages the firm is judged on, so the decision can be checked on them later."""
        self._store.save_snapshot(
            Snapshot(
                run_id=firm.run_id,
                profile=firm.profile.name,
                key=firm.key,
                candidate=firm.candidate,
                site=site,
                saved_at=firm.now,
            )
        )

    async def _assess_all(
        self, firm: _Firm, dossier: Dossier
    ) -> list[tuple[Assessment, ModelReply]]:
        """Ask the model `model_calls` times at once; the answers in call order. Calls that fail
        are left out; all failing skips the firm. A deterministic model would repeat itself, so
        it is asked once."""
        calls = 1 if self._model.deterministic else self._model_calls
        outcomes = await asyncio.gather(
            *(self._assess(firm, dossier, call) for call in range(1, calls + 1)),
            return_exceptions=True,
        )
        answers: list[tuple[Assessment, ModelReply]] = []
        unanswered: list[_UnansweredError] = []
        for outcome in outcomes:
            if isinstance(outcome, _UnansweredError):
                unanswered.append(outcome)
            elif isinstance(outcome, BaseException):
                raise outcome  # a bug, not an unanswered call: let it surface
            else:
                answers.append(outcome)
        if not answers:
            raise unanswered[0]
        return answers

    async def _assess(
        self, firm: _Firm, dossier: Dossier, call: int
    ) -> tuple[Assessment, ModelReply]:
        """Ask the model; an invalid answer is retried once with the reason, then given up."""
        problem: str | None = None
        for attempt in range(1, ANSWER_ATTEMPTS + 1):
            try:
                reply = await self._model.assess(dossier, firm.profile, problem, firm.lessons)
            except ModelError as error:
                self._record(firm, call, attempt, "error", None, str(error))
                raise _UnansweredError(f"the model did not answer: {error}") from error
            try:
                assessment = parse_answer(reply.text)
            except AnswerError as error:
                self._record(firm, call, attempt, "invalid", reply, reply.text)
                problem = str(error)
                continue
            self._record(firm, call, attempt, "ok", reply, reply.text)
            return assessment, reply
        raise _UnansweredError(
            f"no answer of the model parsed in {ANSWER_ATTEMPTS} attempts: {problem}"
        )

    def _judge(
        self,
        firm: _Firm,
        site: Site,
        *,
        texts: Sequence[PageText],
        signals: Signals,
        answers: Sequence[tuple[Assessment, ModelReply]],
        reachable: bool,
    ) -> LeadResult:
        """Judge each answer on its own, decide from all of them, and show the answer nearest
        the decision."""
        profile = firm.profile
        judged = [
            judge_answer(assessment, texts=texts, reachable=reachable, profile=profile)
            for assessment, _ in answers
        ]
        verdict = combine(judged, profile=profile, previous=self._last_grade(firm))
        shown = judged[verdict.shown]
        unbacked = sum((each.unbacked for each in judged), Unbacked())
        assessment, reply = answers[verdict.shown]
        flags: list[str] = []
        if (dropped := unbacked_flag(shown.unbacked)) is not None:
            flags.append(dropped)
        if shown.other_language:
            flags.append(f"{shown.other_language} reason(s) not in the opener's language")
        opener, opener_flag = check_opener(
            assessment.opener,
            name=firm.candidate.name,
            language=assessment.language,
            profile=profile,
        )
        if opener_flag is not None:
            flags.append(opener_flag)
        if 0 < verdict.held < len(judged):
            flags.append(f"the reasons held in {verdict.held} of {len(judged)} answers")
        if verdict.grade_kept:
            flags.append(
                f"grade {verdict.priority} kept from the last check: the score {verdict.score} "
                f"is within {profile.scoring.grade_margin} points of that grade"
            )
        return firm.result(
            verdict.status,
            verdict.reason,
            score=verdict.score,
            priority=verdict.priority,
            firm_type=assessment.firm_type,
            fits_profile=assessment.fits_profile,
            size=assessment.size,
            pains=shown.pains,
            pitch=shown.pitch.id if shown.pitch is not None else None,
            pitch_label=shown.pitch.label if shown.pitch is not None else None,
            opener=opener,
            language=assessment.language,
            website=site.url,
            email=contact_email(firm.candidate, signals),
            phone=contact_phone(firm.candidate, signals),
            signals=signals,
            flags=flags,
            model=reply.model,
            prompt_version=reply.prompt_version,
            model_fit=assessment.fit_score,
            model_fits=[each.fit_score for each, _ in answers],
            model_scores=[each.score for each in judged],
            unbacked=unbacked.total,
            unbacked_by=unbacked,
            reasons_in_other_language=sum(each.other_language for each in judged),
            reasons_held=verdict.held,
            grade_kept=verdict.grade_kept,
            grade_lines=profile.scoring.lines if verdict.status == "qualified" else None,
        )

    def _last_grade(self, firm: _Firm) -> Priority | None:
        """The grade of the firm's last check, if it qualified then under the profile's present
        lines. The margin is for the model's noise: after a line is moved, the grades start
        again from the scores, so the change shows at once."""
        stored = self._store.find(firm.profile.name, firm.key)
        if stored is None or stored.result.status != "qualified":
            return None
        if stored.result.grade_lines != firm.profile.scoring.lines:
            return None
        return stored.result.priority

    def _save(self, firm: _Firm, result: LeadResult, *, days: int) -> LeadResult:
        """Store a decision; a firm that qualified on its last check and is rejected now is
        marked dropped, so n8n can take it out of the sales list."""
        previous = self._store.find(firm.profile.name, firm.key)
        if (
            result.status == "rejected"
            and previous is not None
            and previous.result.status == "qualified"
        ):
            result = result.model_copy(update={"dropped": True})
        self._store.save(
            result,
            profile=firm.profile.name,
            run_id=firm.run_id,
            recheck_after=firm.now + timedelta(days=days),
        )
        return result

    def _record(
        self,
        firm: _Firm,
        call: int,
        attempt: int,
        outcome: CallOutcome,
        reply: ModelReply | None,
        answer: str,
    ) -> None:
        self._store.record_call(
            ModelCall(
                run_id=firm.run_id,
                key=firm.key,
                model=reply.model if reply is not None else self._model.name,
                prompt_version=reply.prompt_version if reply is not None else "",
                call=call,
                attempt=attempt,
                outcome=outcome,
                input_tokens=reply.input_tokens if reply is not None else 0,
                output_tokens=reply.output_tokens if reply is not None else 0,
                duration_ms=reply.duration_ms if reply is not None else 0,
                cost_usd=reply.cost_usd if reply is not None else None,
                answer=answer,
                created_at=self._clock(),
            )
        )


async def _same_site(firm: _Firm, earlier: _Firm) -> LeadResult:
    return _logged(
        firm.result("skipped", f"same website as {earlier.candidate.name} in this batch")
    )


def _logged(result: LeadResult) -> LeadResult:
    """Every firm's decision goes to the log, so the logs can answer what happened to a firm."""
    log.info(
        "firm key=%s status=%s score=%s reason=%s",
        result.key, result.status, result.score, result.reason,
    )  # fmt: skip
    return result


def _count(results: Sequence[LeadResult]) -> RunCounts:
    statuses = [result.status for result in results]
    return RunCounts(
        qualified=statuses.count("qualified"),
        rejected=statuses.count("rejected"),
        skipped=statuses.count("skipped"),
    )


async def qualify_in_batches(
    qualify: Callable[[QualifyRequest], Awaitable[QualifyResponse]],
    profile: str,
    candidates: Sequence[Candidate],
    run_id: str,
) -> list[LeadResult]:
    """One result per candidate, in order, asked for in batches of the API's size."""
    results: list[LeadResult] = []
    for start in range(0, len(candidates), MAX_BATCH):
        request = QualifyRequest(
            profile=profile, run_id=run_id, candidates=list(candidates[start : start + MAX_BATCH])
        )
        results += (await qualify(request)).results
    return results
