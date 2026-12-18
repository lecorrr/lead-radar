"""The `learn`, `lessons`, `quotes` and `answers` commands, on a run of the rules baseline on the
saved websites."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from lead_radar import cli
from lead_radar.contracts import Lesson
from lead_radar.evaluation import load_cases
from lead_radar.learning_store import LearningStore
from lead_radar.store import SqliteStore
from tests.conftest import NOW, SITES_DIR

pytestmark = pytest.mark.usefixtures("isolated")


@pytest.fixture
def run(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The automation-agency firms of the eval, checked once by the baseline; the database."""
    monkeypatch.setenv("LEAD_RADAR_WEB_FIXTURES", str(SITES_DIR))
    monkeypatch.setenv("LEAD_RADAR_MODEL", "baseline")
    monkeypatch.setenv("LEAD_RADAR_REVIEWER", "baseline")
    candidates = [
        case.candidate.model_dump(mode="json", exclude_none=True)
        for case in load_cases()
        if case.profile == "automation-agency"
    ]
    firms = isolated / "firms.json"
    firms.write_text(json.dumps(candidates, ensure_ascii=False), encoding="utf-8")
    assert cli.main(["qualify", "--input", str(firms)]) == 0
    return isolated / "radar.sqlite3"


def test_learn_reviews_the_latest_run_and_prints_the_note(
    run: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    assert cli.main(["learn"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines() == [
        "Lead radar learning · automation-agency",
        "Reviewed 10 firm(s) with baseline:rules-v1 on their saved pages ($0.00).",
        "This run against the references: 10 of 10 alike; 0 qualified that are not leads, "
        "0 leads rejected.",
        "Lessons: no change.",
    ]
    assert cli.main(["learn", "--reviews", "0"]) == 0
    assert "Reviewed" not in capsys.readouterr().out


def test_learn_without_a_run_or_with_a_negative_budget_says_why(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEAD_RADAR_MODEL", "baseline")
    assert cli.main(["learn"]) == 1
    assert "no run has stored a decision yet" in capsys.readouterr().err
    assert cli.main(["learn", "--reviews", "-1"]) == 1
    assert "--reviews must be 0 or more" in capsys.readouterr().err


def test_learn_about_an_unknown_profile_exits_with_2(
    run: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["learn", "--profile", "nope"]) == 2
    assert "no profile named 'nope'" in capsys.readouterr().err


def test_lessons_are_listed_and_can_be_turned_off(
    run: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    assert cli.main(["lessons"]) == 0
    assert capsys.readouterr().out.startswith("no lesson sets yet")
    assert cli.main(["lessons", "off"]) == 1
    assert "no lessons are in use for automation-agency" in capsys.readouterr().err
    store = SqliteStore.open(run)
    lesson = Lesson("A law firm: you qualified it.", "review", "lexpartners.ua", "n8n-1")
    LearningStore(store).save_lesson_set(
        "automation-agency", "n8n-1", [lesson], status="active", test=None, now=NOW
    )
    store.close()
    assert cli.main(["lessons", "show"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "set 1 in use, drawn 2026-12-05 after run n8n-1",
        "  [review lexpartners.ua n8n-1] A law firm: you qualified it.",
    ]
    cli.main(["doctor"])
    assert "lessons: automation-agency set 1 (1)" in capsys.readouterr().out
    assert cli.main(["lessons", "off"]) == 0
    assert "set 1 is off and will not be used again" in capsys.readouterr().out
    cli.main(["lessons"])
    assert capsys.readouterr().out.startswith("set 1 off,")


def test_quotes_reports_the_latest_run(run: Path, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert cli.main(["quotes"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert re.fullmatch(
        r"No reason was dropped in run cli-\S+ \(10 answer\(s\) about 10 firm\(s\)\)\.", lines[0]
    )
    assert lines[-1] == (
        "The pages of 10 firm(s) were read again, and each firm's count of dropped reasons is the "
        "run's."
    )
    assert cli.main(["quotes", "--run", "n8n-404"]) == 1
    assert "run n8n-404 stored no decisions; runs with saved pages: cli-" in capsys.readouterr().err


def test_quotes_without_a_run_says_why(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["quotes"]) == 1
    assert "no run has saved pages yet" in capsys.readouterr().err


def test_answers_reports_the_latest_run(run: Path, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert cli.main(["answers"]) == 0
    assert re.fullmatch(
        r"Every answer of run cli-\S+ parsed \(10 answer\(s\)\)\.\n", capsys.readouterr().out
    )
    assert cli.main(["answers", "--run", "n8n-404"]) == 1
    assert "run n8n-404 stored no call to the model; the latest run that did is cli-" in (
        capsys.readouterr().err
    )


def test_answers_without_a_run_says_why(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["answers"]) == 1
    assert "the model has answered in no run yet" in capsys.readouterr().err
