from __future__ import annotations

from lead_radar.contracts import CallTotals, LeadResult, RunReview
from lead_radar.review import compare_runs, format_review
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


def test_a_review_shows_every_answers_fit_and_a_lead_that_no_longer_qualifies() -> None:
    results = (
        result("calm.ua", "qualified", "Routine reports: x", score=84, priority="A",
               model_fit=84, model_fits=[82, 84, 86]),
        result("noisy.ua", "qualified", "Request triage: x", score=70, priority="B",
               model_fit=70, model_fits=[45, 70, 73]),
        result("gone.ua", "rejected", "not the kind of firm the profile is for",
               model_fit=40, model_fits=[40, 35, 52], dropped=True),
    )  # fmt: skip
    text = format_review(RunReview("n8n-10", results, fits={}, calls=()))
    assert "model fit 70 (answers 45, 70, 73)" in text
    assert "[rejected, was qualified] Gone | gone.ua | law firm" in text
    assert "spread of a firm's answers: median 17, widest 28 (Noisy)" in text
    assert "model fit of the qualified: lowest 70, median 77, highest 84" in text
    assert "no longer qualified: 1, taken out of the sales list" in text


def test_a_review_shows_every_answers_score_kept_grades_and_split_answers() -> None:
    results = (
        result("kept.ua", "qualified", "Routine reports: x", score=82, priority="B",
               model_fit=82, model_fits=[80, 82, 84], model_scores=[80, 82, 84],
               reasons_held=3, grade_kept=True),
        result("split.ua", "qualified", "Document intake: x", score=82, priority="A",
               model_fit=82, model_fits=[69, 82, 82], model_scores=[69, 82, 82], reasons_held=2),
    )  # fmt: skip
    text = format_review(RunReview("n8n-20", results, fits={}, calls=()))
    assert "[B  82, grade kept] Kept | kept.ua | law firm" in text
    assert "score 82 (answers 80, 82, 84) | Routine reports: x" in text
    assert "score 82 (answers 69, 82, 82), reasons held in 2 of 3 | Document intake: x" in text
    assert "spread of a firm's answers: median 8.5, widest 13 (Split)" in text
    assert "grades kept from the last check, the score within the margin: 1" in text
    assert "score of the qualified: lowest 82, median 82, highest 82" in text


def test_a_comparison_names_the_changed_decisions_grades_and_scores() -> None:
    def run(run_id: str, *results: LeadResult) -> RunReview:
        return RunReview(run_id, results, fits={}, calls=())

    old = run(
        "n8n-7",
        result("same.ua", "qualified", "x", score=86, priority="A"),
        result("down.ua", "qualified", "x", score=86, priority="A"),
        result("flip.ua", "qualified", "x", score=70, priority="B"),
        result("dead.ua", "rejected", "x", site_error="unreachable"),
        result("old-only.ua", "rejected", "x"),
    )
    new = run(
        "n8n-9",
        result("same.ua", "qualified", "x", score=78, priority="A", grade_kept=True),
        result("down.ua", "qualified", "x", score=75, priority="B"),
        result("flip.ua", "rejected", "x"),
        result("dead.ua", "rejected", "x", site_error="unreachable"),
    )
    assert compare_runs(old, new).splitlines() == [
        "n8n-7 -> n8n-9: 4 firms in both runs",
        "decisions: 3 the same, 1 changed",
        "  B 70 -> rejected: Flip | flip.ua",
        "grades: 1 of the 2 firms qualified in both kept their grade (1 by the margin), 1 changed",
        "  A 86 -> B 75: Down",
        "scores of the firms qualified in both: median change 9.5, largest 11 (Down 86 -> 75)",
        "only in n8n-7: 1; only in n8n-9: 0",
    ]


def test_a_comparison_without_firms_qualified_in_both_says_so() -> None:
    old = RunReview("r1", (result("a.ua", "qualified", "x", score=90, priority="A"),), {}, ())
    new = RunReview("r2", (result("a.ua", "rejected", "x"),), {}, ())
    assert "grades: no firm qualified in both runs" in compare_runs(old, new).splitlines()
