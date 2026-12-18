"""The work behind `lead-radar answers`: a run's answers that did not parse, each with why, what
its retry brought and how long its quotes were. The answers are parsed again as the run stored
them, so the report also says when one parses now: the parser changed since the run.

An answer that does not parse is asked for again once, with the reason; when the retry fails
too, the call is given up, and a firm none of whose calls brought an answer gets no decision.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from lead_radar.qualify import ANSWER_ATTEMPTS, AnswerError, load_answer, parse_answer
from lead_radar.store import CallOutcome, ModelCall, SqliteStore

SHOWN_CHARS = 160  # how much of the end of an answer that is not JSON the report shows

_RETRY = {
    "ok": "parsed",
    "invalid": "did not parse either",
    "error": "the model did not answer, so the call was given up",
}


class AnswerReportError(Exception):
    """There is no run to report on; the message says why."""


@dataclass(frozen=True, slots=True)
class UnparsedAnswer:
    """One answer that did not parse: which firm, call and attempt, and with which prompt."""

    key: str
    call: int
    attempt: int
    prompt_version: str
    why: str | None  # None when it parses now
    retry: CallOutcome | None  # what the call's next attempt brought; None when there was none
    quote_chars: tuple[int, ...] | None  # each quote's length; None when it is not JSON
    ending: str  # the answer's last SHOWN_CHARS characters


@dataclass(frozen=True, slots=True)
class AnswerReport:
    run_id: str
    answers: int  # the calls that brought an answer, parsed or not, retries included
    unparsed: tuple[UnparsedAnswer, ...]


def report_unparsed_answers(store: SqliteStore, run_id: str | None = None) -> AnswerReport:
    """The answers of one run that did not parse: the latest run the model answered in unless
    one is named."""
    latest = store.latest_call_run()
    if latest is None:
        raise AnswerReportError("the model has answered in no run yet: run the workflow first")
    run_id = latest if run_id is None else run_id
    calls = store.calls_of(run_id)
    if not calls:
        raise AnswerReportError(
            f"run {run_id} stored no call to the model; the latest run that did is {latest}"
        )
    answered = sum(1 for call in calls if call.outcome != "error")
    return AnswerReport(run_id, answered, unparsed_answers(calls))


def unparsed_answers(calls: Sequence[ModelCall]) -> tuple[UnparsedAnswer, ...]:
    """The answers among a run's calls that did not parse, in the order they came."""
    outcomes = {(call.key, call.call, call.attempt): call.outcome for call in calls}
    return tuple(
        UnparsedAnswer(
            key=call.key,
            call=call.call,
            attempt=call.attempt,
            prompt_version=call.prompt_version,
            why=_why(call.answer),
            retry=outcomes.get((call.key, call.call, call.attempt + 1)),
            quote_chars=_quote_chars(call.answer),
            ending=call.answer[-SHOWN_CHARS:],
        )
        for call in calls
        if call.outcome == "invalid"
    )


def format_answer_report(report: AnswerReport) -> str:
    """The answers that did not parse one by one, or that every answer parsed."""
    if not report.unparsed:
        return f"Every answer of run {report.run_id} parsed ({report.answers} answer(s))."
    lines = [
        f"Answers that did not parse in run {report.run_id}: {len(report.unparsed)} of "
        f"{report.answers} answer(s)."
    ]
    for number, answer in enumerate(report.unparsed, start=1):
        lines += ["", *_format_answer(number, answer)]
    return "\n".join(lines)


def _format_answer(number: int, answer: UnparsedAnswer) -> list[str]:
    why = answer.why or "it parses now: the parser changed since the run"
    lines = [
        f"{number}. {answer.key}, call {answer.call}, attempt {answer.attempt} "
        f"({answer.prompt_version})",
        f"   why:    {why}",
        f"   retry:  {_retry_text(answer)}",
    ]
    if answer.quote_chars is None:
        lines.append(f"   ends:   {answer.ending!r}")
    elif answer.quote_chars:
        sizes = ", ".join(str(size) for size in answer.quote_chars)
        lines.append(f"   quotes: {sizes} characters")
    else:
        lines.append("   quotes: none")
    return lines


def _retry_text(answer: UnparsedAnswer) -> str:
    if answer.retry is not None:
        return _RETRY[answer.retry]
    if answer.attempt >= ANSWER_ATTEMPTS:
        return "none: this was the retry, so the call was given up"
    return "none stored"


def _why(answer: str) -> str | None:
    try:
        parse_answer(answer)
    except AnswerError as error:
        return str(error)
    return None


def _quote_chars(answer: str) -> tuple[int, ...] | None:
    """Each quote's length in characters, when the answer is JSON; a quote that is not text is
    left out."""
    try:
        data = load_answer(answer)
    except AnswerError:
        return None
    pains = data.get("pains") if isinstance(data, dict) else None
    if not isinstance(pains, list):
        return ()
    return tuple(
        len(pain["evidence"])
        for pain in pains
        if isinstance(pain, dict) and isinstance(pain.get("evidence"), str)
    )
