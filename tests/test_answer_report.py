"""The `answers` report: a run's answers that did not parse, with why, what each retry brought and
how long the quotes were."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from lead_radar.answer_report import (
    SHOWN_CHARS,
    AnswerReport,
    AnswerReportError,
    format_answer_report,
    report_unparsed_answers,
    unparsed_answers,
)
from lead_radar.qualify import AnswerError, parse_answer
from lead_radar.store import ModelCall, SqliteStore
from tests.conftest import NOW


def answer(*quotes: str) -> str:
    return json.dumps(
        {
            "firm_type": "law firm",
            "fits_profile": True,
            "fit_score": 74,
            "size": "small",
            "pains": [{"pain": "Contracts written by hand", "evidence": quote} for quote in quotes],
            "pitch": "document intake",
            "opener": "Добрий день",
            "language": "uk",
        },
        ensure_ascii=False,
    )


GOOD = answer("Ми готуємо договори для бізнесу щодня")
# as in run n8n-59: the second quote is past the schema's 500 characters
LONG = answer("ф" * 397, "ф" * 611)


def call(
    key: str = "uip.com.ua",
    *,
    number: int = 1,
    attempt: int = 1,
    outcome: str = "ok",
    text: str = GOOD,
) -> ModelCall:
    return ModelCall(
        run_id="n8n-59",
        key=key,
        model="openai:gpt-6-luna",
        prompt_version="qualify-v2+L3",
        attempt=attempt,
        outcome=outcome,  # type: ignore[arg-type]
        input_tokens=100,
        output_tokens=10,
        duration_ms=5,
        cost_usd=0.001,
        answer=text,
        created_at=NOW,
        call=number,
    )


def test_the_answers_here_are_what_the_schema_says() -> None:
    parse_answer(GOOD)
    with pytest.raises(AnswerError, match=r"pains\.1\.evidence: String should have at most 500"):
        parse_answer(LONG)


def test_a_quote_past_the_schema_shows_why_its_retry_and_how_long_the_quotes_were() -> None:
    [unparsed] = unparsed_answers(
        [call("a.ua"), call(outcome="invalid", text=LONG), call(attempt=2)]
    )
    assert (unparsed.key, unparsed.call, unparsed.attempt, unparsed.retry) == (
        "uip.com.ua",
        1,
        1,
        "ok",
    )
    assert unparsed.why is not None
    assert "pains.1.evidence" in unparsed.why
    assert unparsed.quote_chars == (397, 611)


@pytest.mark.parametrize(
    ("calls", "retries"),
    [
        pytest.param([call(outcome="invalid", text="{}")], [None], id="none stored"),
        pytest.param(
            [call(outcome="invalid", text="{}"), call(attempt=2, outcome="invalid", text="{}")],
            ["invalid", None],
            id="the retry did not parse either",
        ),
        pytest.param(
            [call(outcome="invalid", text="{}"), call(attempt=2, outcome="error", text="timeout")],
            ["error"],
            id="no answer to the retry",
        ),
        pytest.param(
            [call(number=2, outcome="invalid", text="{}"), call(number=2, attempt=2)],
            ["ok"],
            id="the retry of a later call",
        ),
        pytest.param(
            [call(outcome="invalid", text="{}"), call(number=2, attempt=2)],
            [None],
            id="another call's retry",
        ),
        pytest.param(
            [call(outcome="invalid", text="{}"), call("a.ua", attempt=2)],
            [None],
            id="another firm's retry",
        ),
    ],
)
def test_each_answer_gets_the_retry_of_its_own_call(
    calls: list[ModelCall], retries: list[str | None]
) -> None:
    assert [each.retry for each in unparsed_answers(calls)] == retries


@pytest.mark.parametrize(
    ("text", "quote_chars"),
    [
        pytest.param(LONG, (397, 611), id="each quote"),
        pytest.param("{}", (), id="JSON without pains"),
        pytest.param('{"pains": [{"evidence": 5}, "x"]}', (), id="pains without text"),
        pytest.param('```json\n{"pains": [{"evidence": "abc"}]}\n```', (3,), id="in a fence"),
        pytest.param('Sure! {"pains": [', None, id="not JSON"),
    ],
)
def test_the_quotes_are_measured_when_the_answer_is_json(
    text: str, quote_chars: tuple[int, ...] | None
) -> None:
    [unparsed] = unparsed_answers([call(outcome="invalid", text=text)])
    assert unparsed.quote_chars == quote_chars


def test_an_answer_that_is_not_json_keeps_its_end() -> None:
    text = "x" * 400 + "END"
    [unparsed] = unparsed_answers([call(outcome="invalid", text=text)])
    assert unparsed.why is not None
    assert unparsed.why.startswith("the answer is not valid JSON")
    assert unparsed.ending == text[-SHOWN_CHARS:]


def test_the_report_names_each_answer_and_what_came_of_it() -> None:
    calls = [
        call("a.ua"),
        call(outcome="invalid", text=LONG),
        call(attempt=2),
        call("b.ua", outcome="invalid", text='Sure! {"pains": ['),
        call("b.ua", attempt=2, outcome="invalid", text="{}"),
    ]
    text = format_answer_report(AnswerReport("n8n-59", 5, unparsed_answers(calls)))
    lines = text.splitlines()
    assert lines[0] == "Answers that did not parse in run n8n-59: 3 of 5 answer(s)."
    assert lines[2:6] == [
        "1. uip.com.ua, call 1, attempt 1 (qualify-v2+L3)",
        lines[3],
        "   retry:  parsed",
        "   quotes: 397, 611 characters",
    ]
    assert "at most 500 characters" in lines[3]
    assert "   ends:   'Sure! {\"pains\": ['" in lines
    assert "   retry:  did not parse either" in lines
    assert "   retry:  none: this was the retry, so the call was given up" in lines
    assert "   quotes: none" in lines


def test_a_retry_the_model_did_not_answer_gives_the_call_up() -> None:
    calls = [call(outcome="invalid", text="{}"), call(attempt=2, outcome="error", text="timeout")]
    text = format_answer_report(AnswerReport("n8n-59", 1, unparsed_answers(calls)))
    assert "   retry:  the model did not answer, so the call was given up" in text.splitlines()


def test_an_answer_that_parses_now_says_the_parser_changed() -> None:
    [unparsed] = unparsed_answers([call(outcome="invalid", text=GOOD)])
    assert unparsed.why is None
    text = format_answer_report(AnswerReport("n8n-59", 1, (unparsed,)))
    assert "   why:    it parses now: the parser changed since the run" in text.splitlines()


def test_a_run_whose_answers_all_parsed_says_so() -> None:
    report = AnswerReport("n8n-56", 90, ())
    assert format_answer_report(report) == "Every answer of run n8n-56 parsed (90 answer(s))."


def test_the_report_reads_the_latest_run_unless_one_is_named(store: SqliteStore) -> None:
    store.record_call(replace(call(), run_id="n8n-56"))
    for each in (
        call("a.ua"),
        call(outcome="invalid", text=LONG),
        call(attempt=2),
        call("c.ua", outcome="error", text="timeout"),
    ):
        store.record_call(each)
    latest = report_unparsed_answers(store)
    assert (latest.run_id, latest.answers, len(latest.unparsed)) == ("n8n-59", 3, 1)
    older = report_unparsed_answers(store, "n8n-56")
    assert (older.run_id, older.answers, older.unparsed) == ("n8n-56", 1, ())
    with pytest.raises(
        AnswerReportError,
        match="run n8n-404 stored no call to the model; the latest run that did is n8n-59",
    ):
        report_unparsed_answers(store, "n8n-404")


def test_a_database_without_calls_has_nothing_to_report(store: SqliteStore) -> None:
    with pytest.raises(AnswerReportError, match="the model has answered in no run yet"):
        report_unparsed_answers(store)
