from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from lead_radar.contracts import LeadResult
from lead_radar.store import MIGRATIONS, ModelCall, SqliteStore, StoreError
from tests.conftest import NOW


def result(key: str = "firm.ua", status: str = "qualified") -> LeadResult:
    return LeadResult.model_validate(
        {
            "key": key,
            "source_id": "node/1",
            "name": "Firm",
            "category": "office=accountant",
            "status": status,
            "reason": "test",
            "checked_at": NOW,
        }
    )


def test_migrations_run_once(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "radar.sqlite3")
    assert store.migrate() == len(MIGRATIONS)
    assert store.migrate() == 0
    store.close()


def test_a_database_newer_than_the_code_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "radar.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")
    conn.close()
    with pytest.raises(StoreError, match="schema version"):
        SqliteStore.open(path)


def test_a_check_is_stored_per_profile(store: SqliteStore) -> None:
    store.save(
        result(),
        profile="automation-agency",
        run_id="run-1",
        recheck_after=NOW + timedelta(days=90),
    )
    found = store.find("automation-agency", "firm.ua")
    assert found is not None
    assert (found.run_id, found.result.status, found.recheck_after) == (
        "run-1",
        "qualified",
        NOW + timedelta(days=90),
    )
    assert store.find("recruiting-agency", "firm.ua") is None


def test_a_later_check_replaces_the_earlier(store: SqliteStore) -> None:
    for run_id, status in (("run-1", "qualified"), ("run-2", "rejected")):
        store.save(result(status=status), profile="p", run_id=run_id, recheck_after=NOW)
    found = store.find("p", "firm.ua")
    assert found is not None
    assert (found.run_id, found.result.status) == ("run-2", "rejected")


def test_a_skipped_firm_is_not_stored(store: SqliteStore) -> None:
    with pytest.raises(ValueError, match="not stored"):
        store.save(result(status="skipped"), profile="p", run_id="r", recheck_after=NOW)


def test_do_not_contact_deletes_what_was_stored_for_every_profile(store: SqliteStore) -> None:
    for profile in ("a", "b"):
        store.save(result(), profile=profile, run_id="r", recheck_after=NOW)
    assert store.suppress("firm.ua", note="asked us", now=NOW) == 2
    assert store.is_suppressed("other.ua", "firm.ua")
    assert not store.is_suppressed("other.ua")
    assert not store.is_suppressed()
    assert store.find("a", "firm.ua") is None
    assert [(s.key, s.note) for s in store.suppressed()] == [("firm.ua", "asked us")]
    assert store.unsuppress("firm.ua") is True
    assert store.unsuppress("firm.ua") is False


def test_model_calls_add_up_per_run(store: SqliteStore) -> None:
    for run_id, cost in (("r1", 0.001), ("r1", 0.002), ("r2", 0.5)):
        store.record_call(
            ModelCall(
                run_id=run_id,
                key="firm.ua",
                model="openai:gpt-6-luna",
                prompt_version="v1",
                attempt=1,
                outcome="ok",
                input_tokens=100,
                output_tokens=10,
                duration_ms=5,
                cost_usd=cost,
                answer="{}",
                created_at=NOW,
            )
        )
    assert store.run_cost("r1") == (200, 20, pytest.approx(0.003))
    assert store.run_cost("none") == (0, 0, 0.0)
    assert store.counts()["model_calls"] == 3


def test_a_run_review_holds_its_results_the_model_fit_and_the_cost(store: SqliteStore) -> None:
    assert store.run_review() is None
    later = NOW + timedelta(hours=1)
    store.save(result("old.ua"), profile="p", run_id="r1", recheck_after=later)
    newer = result("new.ua").model_copy(update={"checked_at": later})
    store.save(newer, profile="p", run_id="r2", recheck_after=later)
    for outcome, answer in (("invalid", "not json"), ("ok", '{"fit_score": 77}')):
        store.record_call(
            ModelCall(
                run_id="r2",
                key="new.ua",
                model="openai:gpt-6-luna",
                prompt_version="v1",
                attempt=1,
                outcome=outcome,  # type: ignore[arg-type]
                input_tokens=100,
                output_tokens=10,
                duration_ms=40,
                cost_usd=0.001,
                answer=answer,
                created_at=later,
            )
        )
    review = store.run_review()
    assert review is not None
    assert review.run_id == "r2"
    assert [r.key for r in review.results] == ["new.ua"]
    assert dict(review.fits) == {"new.ua": 77}
    assert [(c.outcome, c.calls) for c in review.calls] == [("invalid", 1), ("ok", 1)]
    older = store.run_review("r1")
    assert older is not None
    assert [r.key for r in older.results] == ["old.ua"]
    assert store.run_review("missing") is None
