from __future__ import annotations

import pytest

from lead_radar.agreement import (
    Agreement,
    Decided,
    format_agreement,
    format_trials,
    share,
    wilson_interval,
)
from lead_radar.contracts import Label, LeadResult, Pain
from tests.conftest import NOW


@pytest.mark.parametrize(
    ("passed", "total", "low", "high"),
    [(19, 20, 0.764, 0.991), (0, 10, 0.0, 0.278), (10, 10, 0.722, 1.0)],
)
def test_wilson_interval(passed: int, total: int, low: float, high: float) -> None:
    interval = wilson_interval(passed, total)
    assert interval == (pytest.approx(low, abs=1e-3), pytest.approx(high, abs=1e-3))
    assert wilson_interval(0, 0) == (0.0, 1.0)


def test_a_share_has_its_interval_and_nothing_to_count_is_said() -> None:
    assert share(8, 10) == "8 of 10, 80% (95% interval 49% to 94%)"
    assert share(8, 10, named=False) == "8 of 10, 80% (49% to 94%)"
    assert share(0, 0) == "none to count"


def firm(
    key: str,
    *,
    lead: bool,
    status: str | None,
    grade: str | None = None,
    score: int | None = None,
    note: str = "",
) -> Decided:
    label = Label("p", key, "r1", lead, note, NOW)
    if status is None:
        return Decided(label, None)
    pains = [Pain(text=f"why {key}", evidence="e", page_url="u")] if status == "qualified" else []
    result = LeadResult.model_validate(
        {
            "key": key,
            "source_id": "n/1",
            "name": key.split(".", maxsplit=1)[0].title(),
            "category": "office=lawyer",
            "status": status,
            "reason": f"reason {key}",
            "score": score,
            "priority": grade,
            "pains": pains,
            "checked_at": NOW,
        }
    )
    return Decided(label, result)


SAMPLE = Agreement(
    (
        firm("a.ua", lead=True, status="qualified", grade="A", score=88),
        firm("b.ua", lead=True, status="qualified", grade="B", score=72),
        firm("c.ua", lead=False, status="qualified", grade="C", score=63, note="a chain"),
        firm("d.ua", lead=False, status="qualified", grade="B", score=75),
        firm("e.ua", lead=True, status="rejected", score=41),
        firm("f.ua", lead=False, status="rejected", score=12),
        firm("g.ua", lead=True, status="skipped"),
        firm("h.ua", lead=False, status=None),
    )
)


def test_counts_leave_out_firms_without_a_decision() -> None:
    assert (SAMPLE.true_leads, SAMPLE.qualified_firms, SAMPLE.decided_leads) == (2, 4, 3)
    assert (SAMPLE.agreed, len(SAMPLE.decided), len(SAMPLE.undecided)) == (3, 6, 2)


def test_the_surest_mistakes_come_first() -> None:
    assert [each.label.key for each in SAMPLE.disagreements] == ["d.ua", "c.ua", "e.ua"]


def test_the_report_gives_the_shares_grades_and_each_difference() -> None:
    lines = format_agreement(SAMPLE, "heading").splitlines()
    assert lines == [
        "heading",
        "labelled firms: 8 (4 leads, 4 not)",
        "agree on 3 of 6, 50% (95% interval 19% to 81%)",
        "precision, qualified firms that are leads: 2 of 4, 50% (95% interval 15% to 85%)",
        "recall, leads that were qualified: 2 of 3, 67% (95% interval 21% to 94%)",
        "leads among the qualified, by grade: A 1 of 1, B 1 of 2, C 0 of 1",
        "no decision to compare: 2 (g.ua, h.ua)",
        "disagreements: 3",
        "  [B 75] D | d.ua | you: not a lead",
        "      why: why d.ua",
        "  [C 63] C | c.ua | you: not a lead (a chain)",
        "      why: why c.ua",
        "  [rejected] E | e.ua | you: a lead",
        "      score 41: reason e.ua",
    ]


def test_with_no_decisions_the_report_says_so() -> None:
    nothing = Agreement((firm("h.ua", lead=True, status=None),))
    assert format_agreement(nothing, "h").splitlines()[-1] == (
        "none of them has a decision to compare"
    )


def test_trials_show_each_run_and_how_steady_the_decisions_are() -> None:
    second = Agreement(
        (
            firm("a.ua", lead=True, status="qualified", grade="A", score=86),
            firm("b.ua", lead=True, status="rejected", score=55),
            *SAMPLE.firms[2:],
        )
    )
    lines = format_trials([SAMPLE, second], "heading").splitlines()
    assert lines[:2] == ["heading", "(in brackets: 95% intervals)"]
    assert lines[2] == (
        "trial 1: agree on 3 of 6, 50% (19% to 81%); precision 2 of 4, 50% (15% to 85%); "
        "recall 2 of 3, 67% (21% to 94%); no decision for 2"
    )
    assert lines[3].startswith("trial 2: agree on 2 of 6, 33%")
    assert lines[4] == "the same decision in every trial: 7 of 8 firms"
    assert lines[5] == "firms decided against their label: 4"
    assert lines[6] == "  B | b.ua | you: a lead | against it in 1 of 2 (B 72, rejected)"
    assert format_trials([], "heading") == "heading"
