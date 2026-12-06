from __future__ import annotations

from pathlib import Path

import pytest

from lead_radar.config import Settings
from lead_radar.contracts import LeadResult
from lead_radar.evaluation import (
    CASES_FILE,
    EvalCase,
    format_report,
    judge,
    load_cases,
    run_eval,
    save_report,
    wilson_interval,
)
from lead_radar.qualify import parse_website
from lead_radar.signals import site_key
from tests.conftest import NOW, SITES_DIR


def test_every_case_has_its_saved_site_and_both_sets_are_used() -> None:
    cases = load_cases()
    assert {case.set for case in cases} == {"dev", "test"}
    assert {case.expect.status for case in cases} == {"qualified", "rejected", "skipped"}
    for case in cases:
        website = case.candidate.website
        if website is None or case.candidate.brand:
            continue  # skipped or rejected before the site is read
        assert (SITES_DIR / site_key(parse_website(website))).is_dir(), case.id


@pytest.mark.parametrize(
    ("passed", "total", "low", "high"),
    [(19, 20, 0.764, 0.991), (0, 10, 0.0, 0.278), (10, 10, 0.722, 1.0)],
)
def test_wilson_interval(passed: int, total: int, low: float, high: float) -> None:
    interval = wilson_interval(passed, total)
    assert interval == (pytest.approx(low, abs=1e-3), pytest.approx(high, abs=1e-3))
    assert wilson_interval(0, 0) == (0.0, 1.0)


def test_judge_checks_the_pitch_only_for_expected_leads() -> None:
    case = load_cases()[0]
    assert case.expect.pitch == "document-intake"
    result = LeadResult(
        key="k",
        source_id="s",
        name="n",
        category="office=accountant",
        status="qualified",
        reason="r",
        pitch="reporting",
        checked_at=NOW,
    )
    assert judge(case, result) == (False, "qualified (reporting)")
    assert judge(case, result.model_copy(update={"pitch": "document-intake"}))[0] is True
    rejected = EvalCase.model_validate(
        {**case.model_dump(), "expect": {"status": "rejected", "pitch": "x"}}
    )
    assert judge(rejected, result.model_copy(update={"status": "rejected"}))[0] is True


async def test_the_baseline_passes_every_case_on_the_saved_sites(tmp_path: Path) -> None:
    report = await run_eval(Settings(), load_cases(CASES_FILE), model_kind="baseline", trials=2)
    assert (report.passed, report.total) == (34, 34)
    assert report.by_set["test"].total == 12
    text = format_report(report)
    assert "passed 34 of 34" in text
    assert "failures: 0" in text
    saved = save_report(report, tmp_path)
    assert saved.name.endswith("baseline-rules-v1.json")
