"""The work behind `lead-radar quotes`: a run's dropped reasons, read again from its saved pages."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from lead_radar.contracts import Profile
from lead_radar.quote_causes import Explanation, Passage
from lead_radar.quote_report import (
    DroppedReason,
    QuoteReport,
    QuoteReportError,
    Recount,
    format_quote_report,
    report_dropped_quotes,
)
from lead_radar.store import SqliteStore
from lead_radar.website import SiteReader
from tests.conftest import NOW, Clock, make_candidate, make_qualifier
from tests.test_service import ScriptedModel, answer, request
from tests.test_store import call, checked, result

KEPT = {"pain": "typed in by hand", "evidence": "наші бухгалтери вносять їх у BAS вручну"}


def reason(pain: str, evidence: str) -> dict[str, str]:
    return {"pain": pain, "evidence": evidence}


async def test_a_runs_dropped_reasons_are_explained_from_its_saved_pages(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    model = ScriptedModel(
        answer(
            pains=[
                KEPT,
                reason("joined", "Працюємо з 2009 року, а наші бухгалтери вносять їх у BAS вручну"),
                reason("short", "первинні документи"),
            ]
        ),
        answer(pains=[KEPT, reason("translated", "Мы обрабатываем тысячи первичных документов")]),
        answer(
            pains=[
                KEPT,
                KEPT,
                # other marks between the words than the page has: the check keeps it
                reason("spacing", "Вакансії: шукаємо бухгалтера з первинної документації"),
            ]
        ),
    )
    qualifier = make_qualifier(profiles, reader, store, model=model, model_calls=3)
    await qualifier.qualify(request(make_candidate(website="auditplus.com.ua"), run_id="n8n-7"))

    report = report_dropped_quotes(store)

    assert (report.run_id, report.firms, report.answers, report.unreadable) == ("n8n-7", 1, 3, 0)
    found = [
        (each.call, each.problem, each.explanation.cause if each.explanation else None)
        for each in report.dropped
    ]
    assert found == [
        (1, "not on the site", "joined"),
        (1, "too short", None),
        (2, "not on the site", "another language"),
        (3, "repeated", None),
    ]
    assert report.recounts == ()  # read again, the pages give the run's own count
    text = format_quote_report(report)
    assert text.startswith("Dropped reasons in run n8n-7: 4 in 1 of 1 firm(s) (3 answer(s)).")
    assert "the quote is in Russian, the pages in Ukrainian" in text
    assert "too short (2 word(s); a quote needs at least 4; on the page)" in text


async def test_a_named_run_is_reported_and_an_unknown_one_says_which_runs_have_pages(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    runs = [("n8n-1", "auditplus.com.ua", 0), ("n8n-2", "buh-servis.kiev.ua", 1)]
    for run_id, website, hours in runs:
        clock = Clock(NOW + timedelta(hours=hours))
        model = ScriptedModel(answer())
        qualifier = make_qualifier(profiles, reader, store, model=model, clock=clock)
        await qualifier.qualify(request(make_candidate(website=website), run_id=run_id))
    assert report_dropped_quotes(store).run_id == "n8n-2"
    assert report_dropped_quotes(store, "n8n-1").run_id == "n8n-1"
    with pytest.raises(QuoteReportError, match="runs with saved pages: n8n-2, n8n-1"):
        report_dropped_quotes(store, "n8n-9")


def test_without_saved_pages_there_is_nothing_to_report(store: SqliteStore) -> None:
    with pytest.raises(QuoteReportError, match="no run has saved pages yet"):
        report_dropped_quotes(store)


def test_firms_without_pages_or_with_answers_that_no_longer_parse_are_named(
    store: SqliteStore,
) -> None:
    checked(store, "r1", "paged.ua")
    store.record_call(replace(call("r1", key="paged.ua"), answer="not an answer any more"))
    unpaged = checked_without_pages(store, "r1", "unpaged.ua")
    store.record_call(replace(call("r1", key=unpaged), answer=answer()))
    checked(store, "r1", "no-model.ua")  # decided before the model was asked: not a firm here

    report = report_dropped_quotes(store, "r1")

    assert (report.firms, report.answers, report.unreadable) == (1, 0, 1)
    assert report.without_pages == ("unpaged.ua",)
    assert report.dropped == ()


def test_a_run_whose_pages_are_no_longer_saved_says_so(store: SqliteStore) -> None:
    checked(store, "r2", "kept.ua")
    store.record_call(replace(call("r1", key="gone.ua"), answer=answer()))
    checked_without_pages(store, "r1", "gone.ua")
    with pytest.raises(QuoteReportError, match="the pages of run r1 are no longer saved"):
        report_dropped_quotes(store, "r1")


def test_a_count_that_differs_from_the_runs_is_reported(store: SqliteStore) -> None:
    checked(store, "r1", "firm.ua")  # its saved page says "Первинні документи вручну"
    store.record_call(
        replace(
            call("r1", key="firm.ua"),
            answer=answer(pains=[reason("made up", "ми обробляємо тисячі документів щодня")]),
        )
    )
    report = report_dropped_quotes(store, "r1")
    assert [(each.key, each.now, each.in_run) for each in report.recounts] == [("firm.ua", 1, 0)]
    assert [each.explanation.cause for each in report.dropped if each.explanation] == ["own words"]


def checked_without_pages(store: SqliteStore, run_id: str, key: str) -> str:
    """A firm decided in a run whose pages were not saved."""
    store.save(result(key), profile="p", run_id=run_id, recheck_after=result(key).checked_at)
    return key


def dropped(key: str, call: int, problem: str, cause: str | None = None) -> DroppedReason:
    explanation = (
        None
        if cause is None
        else Explanation(
            cause,  # type: ignore[arg-type]
            "the quote is in Ukrainian, the pages in Russian",
            (Passage("https://f.ua/ru/", "Мы ведем учет клиентов", 0.62),),
        )
    )
    return DroppedReason(
        key=key,
        call=call,
        reason="Ведуть облік вручну",
        quote="ми ведемо облік клієнтів" if problem != "too short" else "облік вручну",
        problem=problem,  # type: ignore[arg-type]
        on_page=problem != "not on the site",
        explanation=explanation,
    )


def test_the_report_lists_each_dropped_reason_and_counts_the_causes() -> None:
    report = QuoteReport(
        run_id="n8n-50",
        firms=10,
        answers=30,
        dropped=(
            dropped("a.ua", 2, "not on the site", "another language"),
            dropped("a.ua", 3, "too short"),
            dropped("b.ua", 1, "not on the site", "another language"),
        ),
        recounts=(),
        without_pages=(),
        unreadable=0,
    )
    lines = format_quote_report(report).splitlines()
    assert lines[0] == "Dropped reasons in run n8n-50: 3 in 2 of 10 firm(s) (30 answer(s))."
    assert "1. a.ua, answer 2: not on the site, another language" in lines
    assert "   closest: Мы ведем учет клиентов (62% alike)" in lines
    assert (
        "2. a.ua, answer 3: too short (2 word(s); a quote needs at least 4; on the page)" in lines
    )
    causes = lines[lines.index("Causes:") + 1 :]
    assert causes[:2] == [
        "  not on the site, another language  2",
        "  too short                          1",
    ]
    assert lines[-1].startswith("The pages of 10 firm(s) were read again")


def test_the_report_says_when_the_pages_no_longer_read_as_in_the_run() -> None:
    report = QuoteReport(
        run_id="r1",
        firms=2,
        answers=6,
        dropped=(),
        recounts=(Recount("a.ua", 0, 1),),
        without_pages=("b.ua",),
        unreadable=1,
    )
    lines = format_quote_report(report).splitlines()
    assert lines[0] == "No reason was dropped in run r1 (6 answer(s) about 2 firm(s))."
    assert lines[-3:] == [
        "For 1 of 2 firm(s) the count of dropped reasons differs from the run's: the pages or "
        "the quote check changed since: a.ua 0 (run: 1).",
        "No saved pages for 1 firm(s), so they were left out: b.ua.",
        "1 stored answer(s) no longer parse and were left out.",
    ]


def test_a_short_quote_says_whether_it_is_on_the_page() -> None:
    reason = DroppedReason("a.ua", 1, "x", "Податковий аудит", "too short", False, None)
    report = QuoteReport("r1", 1, 3, (reason,), (), (), 0)
    assert (
        "1. a.ua, answer 1: too short (2 word(s); a quote needs at least 4; not on the page either)"
    ) in format_quote_report(report).splitlines()


def test_long_text_is_cut_in_the_report() -> None:
    reason = DroppedReason("a.ua", 1, "x", "слово " * 100, "repeated", True, None)
    report = QuoteReport("r1", 1, 3, (reason,), (), (), 0)
    quote_line = next(line for line in format_quote_report(report).splitlines() if "quote:" in line)
    assert quote_line.endswith("\u2026")
    assert len(quote_line) < 320
