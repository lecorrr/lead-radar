from __future__ import annotations

import argparse
import json
import logging
import re
from datetime import timedelta
from pathlib import Path

import pytest

from lead_radar import cli
from lead_radar.contracts import Candidate, LeadResult
from lead_radar.n8n import CREDENTIALS
from lead_radar.store import SqliteStore
from tests.conftest import NOW
from tests.maps import AREA_ID, INSIDE, write_map


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every command here uses a temporary database and .env, never the checkout's."""
    monkeypatch.setenv("LEAD_RADAR_DB_PATH", str(tmp_path / "radar.sqlite3"))
    monkeypatch.setenv("LEAD_RADAR_MAP_DIR", str(tmp_path / "map"))
    monkeypatch.setattr("lead_radar.config.ENV_FILE", tmp_path / "missing.env")
    monkeypatch.setattr("lead_radar.cli.ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(
        "lead_radar.config.Settings.model_config", {**cli.Settings.model_config, "env_file": None}
    )
    return tmp_path


def every_command(parser: argparse.ArgumentParser) -> list[argparse.ArgumentParser]:
    found: list[argparse.ArgumentParser] = []
    for action in parser._actions:  # argparse has no public way to list subcommands
        if isinstance(action, argparse._SubParsersAction):
            for sub in action.choices.values():
                found += every_command(sub) or [sub]
    return found


def test_every_command_has_a_handler() -> None:
    commands = every_command(cli._parser())
    assert len(commands) == 14
    for command in commands:
        assert callable(command.get_default("handler")), command.prog


def test_do_not_contact_list(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["dnc", "add", "https://www.Firm.ua/contacts", "--note", "asked"]) == 0
    assert "firm.ua is on the do-not-contact list" in capsys.readouterr().out
    cli.main(["dnc", "list"])
    assert "firm.ua  added" in capsys.readouterr().out
    cli.main(["dnc", "remove", "firm.ua"])
    assert "firm.ua removed from" in capsys.readouterr().out
    assert cli.main(["dnc", "add", "http://10.0.0.1"]) == 2


def test_eval_on_the_baseline(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("lead_radar.cli.save_report", lambda report: tmp_path / "report.json")
    assert cli.main(["eval", "--model", "baseline", "--set", "test"]) == 0
    assert "passed 6 of 6" in capsys.readouterr().out


def test_qualify_from_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(
        "LEAD_RADAR_WEB_FIXTURES", str(Path(__file__).parents[1] / "evals" / "sites")
    )
    firms = tmp_path / "firms.json"
    firms.write_text(
        json.dumps(
            [
                {
                    "source": "manual",
                    "source_id": "1",
                    "name": "Бух Сервіс",
                    "category": "office=accountant",
                    "website": "buh-servis.kiev.ua",
                }
            ]
        ),
        encoding="utf-8",
    )
    assert cli.main(["qualify", "--input", str(firms), "--model", "baseline"]) == 0
    assert capsys.readouterr().out.startswith("qualified")
    assert cli.main(["review"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("run cli-")
    assert "Бух Сервіс | buh-servis.kiev.ua" in out
    assert cli.main(["review", "--run", "no-such-run"]) == 1
    assert "run no-such-run checked no firms" in capsys.readouterr().err


def test_firms_lists_the_firms_of_an_area_without_n8n(
    isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (isolated / "map").mkdir()
    write_map(isolated / "map" / "ukraine-latest.osm.pbf")
    assert cli.main(["firms", "--area", str(AREA_ID)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith(
        "4 firms in Тестоград (relation 421866), map data of 2026-12-05 21:20 UTC, downloaded "
    )
    assert lines[1] == "office=accountant      Аудит Плюс | auditplus.com.ua"
    assert cli.main(["firms", "--area", str(AREA_ID), "--json", "--label", "Тест"]) == 0
    firms = json.loads(capsys.readouterr().out)
    assert [firm["source_id"] for firm in firms] == list(INSIDE)
    assert firms[0]["city"] == "Тест"
    assert all(Candidate.model_validate(firm) for firm in firms)


def test_firms_explains_an_area_or_profile_it_cannot_use(
    isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (isolated / "map").mkdir()
    write_map(isolated / "map" / "ukraine-latest.osm.pbf")
    assert cli.main(["firms", "--area", "5"]) == 2
    assert "relation 5 is not in ukraine-latest.osm.pbf" in capsys.readouterr().err
    assert cli.main(["firms", "--area", "5", "--profile", "nope"]) == 2
    assert "no profile named 'nope'" in capsys.readouterr().err


def test_review_before_any_run_says_what_to_do(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["review"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "run the Lead radar workflow in n8n first" in captured.err


def test_a_configuration_problem_exits_with_2(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEAD_RADAR_MODLE", "baseline")
    assert cli.main(["doctor"]) == 2
    assert "unknown settings: LEAD_RADAR_MODLE" in capsys.readouterr().err


def test_doctor_reports_each_piece(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEAD_RADAR_MODEL", "baseline")
    monkeypatch.setenv("LEAD_RADAR_API_TOKEN", "x" * 32)
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "ok   profiles: automation-agency, recruiting-agency" in out
    assert "ok   model: rules baseline" in out
    assert (
        "ok   map: none yet; the first search downloads "
        "https://download.geofabrik.de/europe/ukraine/ukraine-latest.osm.pbf" in out
    )


def test_doctor_shows_the_map_copy_and_fails_on_a_damaged_one(
    isolated: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEAD_RADAR_MODEL", "baseline")
    monkeypatch.setenv("LEAD_RADAR_API_TOKEN", "x" * 32)
    (isolated / "map").mkdir()
    copy = write_map(isolated / "map" / "ukraine-latest.osm.pbf")
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert f"ok   map: {copy}, downloaded " in out
    assert re.search(
        r"the first search after \d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC downloads a new one", out
    )
    copy.write_bytes(b"cut short")
    assert cli.main(["doctor"]) == 1
    assert "FAIL map: ukraine-latest.osm.pbf is not a readable OSM file" in capsys.readouterr().out


def test_request_logs_stay_out_of_a_commands_output(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEAD_RADAR_MODEL", "baseline")
    monkeypatch.setenv("LEAD_RADAR_API_TOKEN", "x" * 32)
    for name in ("httpx", "httpcore"):
        monkeypatch.setattr(logging.getLogger(name), "level", logging.NOTSET)
    cli.main(["doctor"])
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING


def test_doctor_fails_without_an_openai_key(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEAD_RADAR_MODEL", "openai")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert cli.main(["doctor"]) == 1
    assert "FAIL model: the openai model needs OPENAI_API_KEY" in capsys.readouterr().out


def test_doctor_names_why_openai_cannot_be_reached(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LEAD_RADAR_MODEL", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")  # nothing listens on port 9
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "FAIL model: APIConnectionError: Connection error.; caused by ConnectError" in out


def test_make_env_writes_the_secrets(isolated: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["make-env"]) == 0
    text = (isolated / ".env").read_text(encoding="utf-8")
    assert "LEAD_RADAR_API_TOKEN=" in text
    assert "LEAD_RADAR_API_TOKEN=\n" not in text


def test_n8n_files_writes_credentials_and_filled_workflows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEAD_RADAR_API_TOKEN", "y" * 40)
    monkeypatch.setenv("AIRTABLE_TOKEN", "patTEST")
    monkeypatch.setenv("AIRTABLE_BASE_ID", "appABCDEFGHIJKLMN")
    output = tmp_path / "n8n-import"
    assert (
        cli.main(["n8n-files", "--output", str(output), "--set", "area_relation_id=2032280"]) == 0
    )
    credentials = json.loads((output / "credentials.json").read_text(encoding="utf-8"))
    assert {c["id"] for c in credentials} == {cred_id for cred_id, _, _ in CREDENTIALS.values()}
    assert (output / "credentials.json").stat().st_mode & 0o077 == 0
    main = json.loads((output / "workflows" / "lead-radar.json").read_text(encoding="utf-8"))
    config = next(node for node in main["nodes"] if node["name"] == "Config")
    values = {a["name"]: a["value"] for a in config["parameters"]["assignments"]["assignments"]}
    assert values["airtable_base_id"] == "appABCDEFGHIJKLMN"
    assert values["area_relation_id"] == 2032280
    assert cli.main(["n8n-files", "--output", str(output), "--set", "no_such_field=1"]) == 2


def stored_run(db: Path, run_id: str, *, status: str, score: int | None, hour: int) -> None:
    store = SqliteStore.open(db)
    checked = NOW + timedelta(hours=hour)
    found = {
        "key": "firm.ua",
        "source_id": "node/1",
        "name": "Firm",
        "category": "office=lawyer",
        "status": status,
        "reason": "x",
        "score": score,
        "priority": "A" if score else None,
        "checked_at": checked,
    }
    store.save(LeadResult.model_validate(found), profile="p", run_id=run_id, recheck_after=checked)
    store.close()


def test_compare_shows_what_changed_between_the_latest_two_runs(
    isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = isolated / "radar.sqlite3"
    assert cli.main(["compare"]) == 1
    assert "fewer than two runs are stored" in capsys.readouterr().err
    stored_run(db, "n8n-7", status="qualified", score=86, hour=0)
    stored_run(db, "n8n-9", status="rejected", score=None, hour=1)
    assert cli.main(["compare"]) == 0
    assert "  A 86 -> rejected: Firm | firm.ua" in capsys.readouterr().out
    assert cli.main(["compare", "n8n-7", "n8n-0"]) == 1
    assert "run n8n-0 checked no firms" in capsys.readouterr().err
    assert cli.main(["compare", "n8n-7"]) == 2


def test_recheck_makes_the_stored_firms_due(
    isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stored_run(isolated / "radar.sqlite3", "n8n-9", status="qualified", score=86, hour=0)
    assert cli.main(["recheck", "--profile", "p"]) == 0
    assert (
        capsys.readouterr().out == "1 stored firm(s) of p will be checked again on the next run\n"
    )
