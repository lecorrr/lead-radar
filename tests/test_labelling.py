"""The labels commands end to end: a run of the rules baseline on the saved websites, its sheet,
labels written into it as a person would, the import, the report and the eval on saved pages."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from pathlib import Path

import pytest

from lead_radar import cli
from lead_radar.contracts import SiteError
from lead_radar.evaluation import load_cases
from lead_radar.website import SavedSites
from tests.conftest import SITES_DIR

pytestmark = pytest.mark.usefixtures("isolated")

# The firms of the eval whose website is read; what the baseline decides about each
READ_SITES = {
    "auditplus.com.ua": True,
    "lexpartners.ua": True,
    "cargoline-broker.com.ua": True,
    "notarius-kovalenko.kiev.ua": False,
    "smartflow.com.ua": False,
    "budsfera-realty.com.ua": False,
    "strahovyi-garant.ua": True,
    "inject-law.com.ua": False,
    "taxbridge.com.ua": True,
    "buh-servis.kiev.ua": True,
}


@pytest.fixture
def run(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The automation-agency firms of the eval, checked once by the baseline; the database."""
    monkeypatch.setenv("LEAD_RADAR_WEB_FIXTURES", str(SITES_DIR))
    candidates = [
        case.candidate.model_dump(mode="json", exclude_none=True)
        for case in load_cases()
        if case.profile == "automation-agency"
    ]
    firms = isolated / "firms.json"
    firms.write_text(json.dumps(candidates, ensure_ascii=False), encoding="utf-8")
    assert cli.main(["qualify", "--input", str(firms), "--model", "baseline"]) == 0
    return isolated / "radar.sqlite3"


def rows_of(sheet: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(sheet.decode("utf-8-sig"), newline="")))


def labelled(sheet: bytes, verdicts: dict[str, tuple[str, str]], delimiter: str = ",") -> bytes:
    """The sheet as a spreadsheet saves it after a person filled in label and note."""
    rows = rows_of(sheet)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]), delimiter=delimiter)
    writer.writeheader()
    for row in rows:
        row["label"], row["note"] = verdicts.get(row["key"], ("", ""))
        writer.writerow(row)
    return out.getvalue().encode("utf-8")


def my_labels() -> dict[str, tuple[str, str]]:
    """The baseline's decisions as a person's labels, except two the person sees otherwise."""
    verdicts = {key: ("lead" if lead else "no", "") for key, lead in READ_SITES.items()}
    verdicts["lexpartners.ua"] = ("no", "one lawyer and a cat")
    verdicts["budsfera-realty.com.ua"] = ("Так", "the new site is busy")
    return verdicts


def test_the_sheet_lists_the_firms_whose_website_was_read(
    run: Path, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    assert cli.main(["labels", "export"]) == 0
    captured = capsysbinary.readouterr()
    rows = rows_of(captured.out)
    assert {row["key"] for row in rows} == set(READ_SITES)
    assert {row["profile"] for row in rows} == {"automation-agency"}
    assert len({row["run"] for row in rows}) == 1
    assert all(row["label"] == "" for row in rows)
    guide = captured.err.decode("utf-8")
    assert "10 firms of run cli-" in guide
    assert "A lead for AI automation agency: A professional-services firm" in guide


def test_labels_are_imported_and_scored_against_the_stored_decisions(
    run: Path, isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sheet = isolated / "labels.csv"
    assert cli.main(["labels", "export", "--output", str(sheet)]) == 0
    sheet.write_bytes(labelled(sheet.read_bytes(), my_labels(), delimiter=";"))
    capsys.readouterr()
    assert cli.main(["labels", "import", str(sheet)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "10 firms read: 10 labels added, 0 changed, 0 cleared, 0 moved to this sheet's run, "
        "0 the same; 0 without a label",
        "labels of automation-agency: 10 (6 leads, 4 not)",
    ]
    assert cli.main(["labels", "report"]) == 0
    report = capsys.readouterr().out
    assert "labelled firms: 10 (6 leads, 4 not)" in report
    assert "agree on 8 of 10, 80% (95% interval 49% to 94%)" in report
    assert "precision, qualified firms that are leads: 5 of 6, 83%" in report
    assert "recall, leads that were qualified: 5 of 6, 83%" in report
    assert "you: not a lead (one lawyer and a cat)" in report
    assert "you: a lead (the new site is busy)" in report
    assert cli.main(["labels", "report", "--run", "n8n-0"]) == 0
    assert "none of them has a decision to compare" in capsys.readouterr().out
    # the same sheet again changes nothing
    assert cli.main(["labels", "import", str(sheet)]) == 0
    assert "10 the same" in capsys.readouterr().out


def test_the_eval_asks_again_on_the_saved_pages_and_not_the_internet(
    run: Path,
    isolated: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sheet = isolated / "labels.csv"
    cli.main(["labels", "export", "--output", str(sheet)])
    filled = labelled(sheet.read_bytes(), my_labels())
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(filled)))
    assert cli.main(["labels", "import"]) == 0
    # the websites are gone; the saved pages are what the eval reads
    monkeypatch.setenv("LEAD_RADAR_WEB_FIXTURES", str(isolated / "no-sites"))
    capsys.readouterr()
    assert cli.main(["labels", "eval", "--model", "baseline", "--trials", "2"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0].startswith("model baseline:rules-v1")
    assert "2 trial(s) on the saved pages of 10 labelled firms" in lines[0]
    assert lines[2].startswith("trial 1: agree on 8 of 10, 80% (49% to 94%)")
    assert lines[3].startswith("trial 2: agree on 8 of 10, 80% (49% to 94%)")
    assert "the same decision in every trial: 10 of 10 firms" in out
    assert "firms decided against their label: 2" in out
    assert "lexpartners.ua | you: not a lead (one lawyer and a cat) | against it in 2 of 2" in out
    saved = Path(lines[-1].removeprefix("report: "))
    assert saved.parent == isolated / "evals"
    decisions = json.loads(saved.read_text(encoding="utf-8"))["decisions"]
    assert len(decisions) == 20


def test_label_commands_say_what_to_do_first(
    isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["labels", "export"]) == 1
    assert "no run has stored a decision yet" in capsys.readouterr().err
    assert cli.main(["labels", "report"]) == 1
    assert "no labels yet" in capsys.readouterr().err
    assert cli.main(["labels", "eval", "--model", "baseline"]) == 1
    assert "no labels yet" in capsys.readouterr().err
    assert cli.main(["labels", "import", str(isolated / "missing.csv")]) == 2
    assert "missing.csv: No such file or directory" in capsys.readouterr().err


def test_an_export_to_a_folder_that_does_not_exist_says_so(
    run: Path, isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    assert cli.main(["labels", "export", "--output", str(isolated / "no" / "labels.csv")]) == 1
    assert "labels.csv: No such file or directory" in capsys.readouterr().err


def test_a_sheet_whose_keys_were_changed_is_refused_whole(
    run: Path, isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sheet = isolated / "labels.csv"
    cli.main(["labels", "export", "--output", str(sheet)])
    text = labelled(sheet.read_bytes(), my_labels()).decode("utf-8")
    sheet.write_text(text.replace("taxbridge.com.ua", "taxbridge.ua"), encoding="utf-8")
    capsys.readouterr()
    assert cli.main(["labels", "import", str(sheet)]) == 2
    err = capsys.readouterr().err
    assert "nothing was imported: row " in err
    assert "did not check taxbridge.ua for automation-agency" in err
    assert cli.main(["labels", "report"]) == 1


def test_labelled_firms_without_saved_pages_are_left_out_and_named(
    run: Path, isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sheet = isolated / "labels.csv"
    cli.main(["labels", "export", "--output", str(sheet)])
    sheet.write_bytes(labelled(sheet.read_bytes(), my_labels()))
    assert cli.main(["labels", "import", str(sheet)]) == 0
    conn = sqlite3.connect(run)
    conn.execute("DELETE FROM snapshots WHERE key = 'smartflow.com.ua'")
    conn.commit()
    capsys.readouterr()
    assert cli.main(["labels", "eval", "--model", "baseline"]) == 0
    out = capsys.readouterr().out
    assert "on the saved pages of 9 labelled firms" in out
    assert "left out, their pages are no longer kept: 1 (smartflow.com.ua)" in out
    conn.execute("DELETE FROM snapshots")  # as a run before 0.5.0 left them
    conn.commit()
    conn.close()
    assert cli.main(["labels", "eval", "--model", "baseline"]) == 1
    err = capsys.readouterr().err
    assert "none of the 10 labelled firms has saved pages" in err
    assert "your labels move to that run's pages" in err


def test_a_run_that_read_no_website_has_nothing_to_label(
    isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    chain = load_cases()[6].candidate
    assert chain.brand == "Нова пошта"
    firms = isolated / "firms.json"
    firms.write_text(json.dumps([chain.model_dump(mode="json")]), encoding="utf-8")
    assert cli.main(["qualify", "--input", str(firms), "--model", "baseline"]) == 0
    capsys.readouterr()
    assert cli.main(["labels", "export"]) == 1
    assert "read no website, so it has no firm to label" in capsys.readouterr().err
    assert cli.main(["labels", "export", "--run", "n8n-0"]) == 1
    assert "run n8n-0 stored no decision; is the run id right?" in capsys.readouterr().err


async def test_saved_sites_answer_only_for_the_sites_they_hold() -> None:
    with pytest.raises(SiteError, match="no saved pages for this site") as raised:
        await SavedSites([]).read("https://firm.ua/")
    assert raised.value.kind == "unreachable"
