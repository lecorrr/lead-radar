from __future__ import annotations

from lead_radar.contracts import CallTotals, LeadResult, RunReview
from lead_radar.review import format_review
from tests.conftest import NOW


def result(key: str, status: str, reason: str, **fields: object) -> LeadResult:
    return LeadResult.model_validate(
        {
            "key": key,
            "source_id": f"node/{key}",
            "name": key.split(".", maxsplit=1)[0].title(),
            "category": "office=lawyer",
            "category_label": "law firm",
            "status": status,
            "reason": reason,
            "checked_at": NOW,
            **fields,
        }
    )


def review() -> RunReview:
    evidence = {"text": "documents come by email", "evidence": "Надсилайте документи на пошту"}
    return RunReview(
        run_id="n8n-7",
        results=(
            result(
                "dead.ua",
                "rejected",
                "website unreachable: dead.ua: DNS lookup failed",
                site_error="unreachable",
            ),
            result("solo.ua", "rejected", "not the kind of firm the profile is for", size="solo"),
            result(
                "second.ua",
                "qualified",
                "Request triage: calls",
                score=72,
                priority="B",
                size="small",
            ),
            result(
                "top.ua",
                "qualified",
                "Document intake: documents by email",
                score=91,
                priority="A",
                size="medium",
                pains=[{**evidence, "page_url": "https://top.ua/"}],
                opener="Добрий день!",
            ),
        ),
        fits={"top.ua": 86, "second.ua": 72, "solo.ua": 30},
        calls=(CallTotals("ok", 3, 11000, 1100, 0.0016, 2900.0),),
    )


def test_leads_come_first_then_firms_turned_down_then_unreadable_sites() -> None:
    heads = [line for line in format_review(review()).splitlines() if line.startswith("[")]
    assert heads == [
        "[A  91] Top | top.ua | law firm",
        "[B  72] Second | second.ua | law firm",
        "[rejected] Solo | solo.ua | law firm",
        "[site unreachable] Dead | dead.ua | law firm",
    ]


def test_a_review_shows_the_model_fit_the_quotes_and_the_cost() -> None:
    text = format_review(review())
    assert "size medium | model fit 86 | Document intake: documents by email" in text
    assert "size solo | model fit 30 | not the kind of firm the profile is for" in text
    assert "why: documents come by email «Надсилайте документи на пошту»" in text
    assert "qualified 2 (A 1, B 1, C 0); rejected 2 (1 site did not answer)" in text
    assert "model fit of the qualified: lowest 72, median 79, highest 86" in text
    assert (
        "model calls ok: 3; 3666 tokens in and 366 out per call; "
        "$0.0016 in all, $0.00053 per call; 2900 ms on average"
    ) in text
