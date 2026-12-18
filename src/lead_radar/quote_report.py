"""The work behind `lead-radar quotes`: the reasons a run dropped, each beside the closest text on
the pages the model saw, and the report as text. The pages are the run's saved copies, read again
the way the run read them; quote_causes.py says why each quote is not on them.

Each firm's dropped reasons are counted again and compared with the count the run stored, so the
report says when the pages no longer read as they did for the run.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from lead_radar.contracts import PageText
from lead_radar.qualify import AnswerError, parse_answer
from lead_radar.quote_causes import Explanation, explain
from lead_radar.quotes import MIN_EVIDENCE_WORDS, DropProblem, check_quotes, quote_as_checked
from lead_radar.signals import collapse, page_text, parse_page
from lead_radar.store import SNAPSHOT_RUNS_KEPT, SqliteStore, StoredAnswer

SHOWN_CHARS = 300  # longer text is cut in the report


class QuoteReportError(Exception):
    """There is no run to report on; the message says why."""


@dataclass(frozen=True, slots=True)
class DroppedReason:
    """A reason the quote check dropped from one answer, and why."""

    key: str
    call: int
    reason: str
    quote: str  # as the model wrote it
    problem: DropProblem
    on_page: bool  # whether the quote is on a page, whatever its problem
    explanation: Explanation | None  # for a quote that is not on the site


@dataclass(frozen=True, slots=True)
class Recount:
    """A firm whose dropped reasons, counted again on its saved pages, differ from the run's."""

    key: str
    now: int
    in_run: int


@dataclass(frozen=True, slots=True)
class QuoteReport:
    run_id: str
    firms: int  # the firms the model answered about whose pages were read again
    answers: int
    dropped: tuple[DroppedReason, ...]
    recounts: tuple[Recount, ...]
    without_pages: tuple[str, ...]  # firms the model answered about whose pages are not saved
    unreadable: int  # stored answers that no longer parse


@dataclass(slots=True)
class _Tally:
    firms: int = 0
    answers: int = 0
    unreadable: int = 0
    dropped: list[DroppedReason] = field(default_factory=list)
    recounts: list[Recount] = field(default_factory=list)
    without_pages: list[str] = field(default_factory=list)


def report_dropped_quotes(store: SqliteStore, run_id: str | None = None) -> QuoteReport:
    """The dropped reasons of one run: the latest run with saved pages unless one is named."""
    if run_id is None:
        run_id = next(iter(store.snapshot_runs()), None)
        if run_id is None:
            raise QuoteReportError("no run has saved pages yet: run the Lead radar workflow first")
    checks = store.checks_of(run_id)
    if not checks:
        saved = ", ".join(store.snapshot_runs()) or "none"
        raise QuoteReportError(f"run {run_id} stored no decisions; runs with saved pages: {saved}")
    answers: dict[str, list[StoredAnswer]] = defaultdict(list)
    for answer in store.answers_of(run_id):
        answers[answer.key].append(answer)
    tally = _Tally()
    for check in checks:
        key = check.result.key
        if not answers[key]:
            continue  # decided without the model: the site was not read, or lacked a signal
        snapshot = store.snapshot(run_id, check.profile, key)
        if snapshot is None:
            tally.without_pages.append(key)
            continue
        texts = [page_text(parse_page(page)) for page in snapshot.site.pages]
        dropped, read = _dropped_reasons(answers[key], texts)
        if len(dropped) != check.result.unbacked:
            tally.recounts.append(Recount(key, len(dropped), check.result.unbacked))
        tally.firms += 1
        tally.answers += read
        tally.unreadable += len(answers[key]) - read
        tally.dropped += dropped
    if not tally.firms and tally.without_pages:
        saved = ", ".join(store.snapshot_runs()) or "none"
        raise QuoteReportError(
            f"the pages of run {run_id} are no longer saved (the latest {SNAPSHOT_RUNS_KEPT} runs "
            f"keep theirs); runs with saved pages: {saved}"
        )
    return QuoteReport(
        run_id=run_id,
        firms=tally.firms,
        answers=tally.answers,
        dropped=tuple(tally.dropped),
        recounts=tuple(tally.recounts),
        without_pages=tuple(tally.without_pages),
        unreadable=tally.unreadable,
    )


def _dropped_reasons(
    answers: Sequence[StoredAnswer], texts: Sequence[PageText]
) -> tuple[list[DroppedReason], int]:
    """The reasons the quote check drops from one firm's answers, in call order, and how many
    of the answers parse. An answer was stored because it parsed, so one that no longer does
    means the answer format changed since; it is left out."""
    dropped: list[DroppedReason] = []
    read = 0
    for answer in answers:
        try:
            assessment = parse_answer(answer.text)
        except AnswerError:
            continue
        read += 1
        for checked in check_quotes(assessment.pains, texts):
            if checked.problem is None:
                continue
            reason = checked.reason
            explanation = (
                explain(reason.evidence, texts) if checked.problem == "not on the site" else None
            )
            dropped.append(
                DroppedReason(
                    key=answer.key,
                    call=answer.call,
                    reason=reason.pain,
                    quote=reason.evidence,
                    problem=checked.problem,
                    on_page=checked.on_page,
                    explanation=explanation,
                )
            )
    return dropped, read


def format_quote_report(report: QuoteReport) -> str:
    """The dropped reasons one by one, then how many each cause explains."""
    firms_dropped = len({reason.key for reason in report.dropped})
    if report.dropped:
        lines = [
            f"Dropped reasons in run {report.run_id}: {len(report.dropped)} in {firms_dropped} "
            f"of {report.firms} firm(s) ({report.answers} answer(s)).",
        ]
    else:
        lines = [
            f"No reason was dropped in run {report.run_id} ({report.answers} answer(s) about "
            f"{report.firms} firm(s))."
        ]
    for number, reason in enumerate(report.dropped, start=1):
        lines += ["", *_format_reason(number, reason)]
    if report.dropped:
        lines += ["", "Causes:"]
        causes = Counter(_cause_label(reason) for reason in report.dropped)
        width = max(len(label) for label in causes)
        lines += [f"  {label:<{width}}  {count}" for label, count in causes.most_common()]
    lines += ["", *_format_checks(report)]
    return "\n".join(lines)


def _format_reason(number: int, reason: DroppedReason) -> list[str]:
    head = f"{number}. {reason.key}, answer {reason.call}: {_cause_label(reason)}"
    words = len(quote_as_checked(reason.quote).split())
    if reason.problem == "too short":
        where = "on the page" if reason.on_page else "not on the page either"
        head += f" ({words} word(s); a quote needs at least {MIN_EVIDENCE_WORDS}; {where})"
    elif reason.problem == "repeated":
        head += " (an earlier reason of the answer has this quote)"
    lines = [head]
    explanation = reason.explanation
    if explanation is not None:
        lines.append(f"   {explanation.detail}")
    lines += [f"   reason:  {_cut(reason.reason)}", f"   quote:   {_cut(reason.quote)}"]
    if explanation is not None:
        label = "piece:  " if explanation.cause == "joined" else "closest:"
        for passage in explanation.passages:
            alike = "" if passage.alike is None else f" ({passage.alike:.0%} alike)"
            lines += [
                f"   {label} {_cut(passage.wording)}{alike}",
                f"            {passage.page_url}",
            ]
    return lines


def _cause_label(reason: DroppedReason) -> str:
    if reason.explanation is None:
        return reason.problem
    return f"{reason.problem}, {reason.explanation.cause}"


def _format_checks(report: QuoteReport) -> list[str]:
    """Whether the pages read again give the run's own counts: they should, unless the pages or
    the code that reads them changed since."""
    lines = []
    if report.recounts:
        differing = ", ".join(
            f"{recount.key} {recount.now} (run: {recount.in_run})" for recount in report.recounts
        )
        lines.append(
            f"For {len(report.recounts)} of {report.firms} firm(s) the count of dropped reasons "
            f"differs from the run's: the pages or the quote check changed since: {differing}."
        )
    else:
        lines.append(
            f"The pages of {report.firms} firm(s) were read again, and each firm's count of "
            "dropped reasons is the run's."
        )
    if report.without_pages:
        lines.append(
            f"No saved pages for {len(report.without_pages)} firm(s), so they were left out: "
            f"{', '.join(report.without_pages)}."
        )
    if report.unreadable:
        lines.append(f"{report.unreadable} stored answer(s) no longer parse and were left out.")
    return lines


def _cut(text: str) -> str:
    text = collapse(text)
    return text if len(text) <= SHOWN_CHARS else text[: SHOWN_CHARS - 1].rstrip() + "\u2026"
