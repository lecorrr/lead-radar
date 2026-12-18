from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from lead_radar.contracts import Label, LeadResult, Page, Site, Snapshot
from lead_radar.migrations import MIGRATIONS
from lead_radar.store import (
    SNAPSHOT_RUNS_KEPT,
    ModelCall,
    SqliteStore,
    StoredAnswer,
    StoreError,
    UnknownCheckError,
)
from tests.conftest import NOW, make_candidate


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


def call(run_id: str, *, call_number: int = 1, key: str = "firm.ua") -> ModelCall:
    return ModelCall(
        run_id=run_id,
        key=key,
        model="openai:gpt-6-luna",
        prompt_version="v2",
        attempt=1,
        outcome="ok",
        input_tokens=100,
        output_tokens=10,
        duration_ms=5,
        cost_usd=0.001,
        answer='{"fit_score": 70}',
        created_at=NOW,
        call=call_number,
    )


def test_a_runs_answers_are_the_ones_its_decisions_were_made_from(store: SqliteStore) -> None:
    store.record_call(replace(call("r1", key="b.ua"), outcome="invalid", answer="not json"))
    store.record_call(replace(call("r1", key="b.ua"), attempt=2, answer='{"b": 1}'))
    store.record_call(replace(call("r1", call_number=2, key="a.ua"), answer='{"a": 2}'))
    store.record_call(replace(call("r1", key="a.ua"), answer='{"a": 1}'))
    store.record_call(replace(call("r1", call_number=3, key="a.ua"), outcome="error", answer="x"))
    store.record_call(call("r2"))
    assert store.answers_of("r1") == [
        StoredAnswer("a.ua", 1, '{"a": 1}'),
        StoredAnswer("a.ua", 2, '{"a": 2}'),
        StoredAnswer("b.ua", 1, '{"b": 1}'),
    ]
    assert store.answers_of("none") == []


def test_a_runs_calls_come_back_as_recorded_in_order(store: SqliteStore) -> None:
    recorded = [
        replace(call("r1", key="b.ua"), outcome="invalid", answer="not json"),
        replace(call("r1", key="b.ua"), attempt=2, cost_usd=None),
        replace(call("r1", call_number=2, key="a.ua"), outcome="error", answer="timed out"),
    ]
    for each in recorded:
        store.record_call(each)
    store.record_call(call("r2"))
    assert store.calls_of("r1") == recorded
    assert store.calls_of("none") == []


def test_the_latest_call_run_is_the_run_of_the_newest_call(store: SqliteStore) -> None:
    assert store.latest_call_run() is None
    store.record_call(call("n8n-2"))
    store.record_call(call("n8n-1"))  # an older run's batch, retried later
    assert store.latest_call_run() == "n8n-1"


def test_a_version_1_database_keeps_its_checks_as_history(tmp_path: Path) -> None:
    path = tmp_path / "radar.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript(f"BEGIN;\n{MIGRATIONS[0]}\nPRAGMA user_version = 1;\nCOMMIT;")
    conn.execute(
        "INSERT INTO firms VALUES ('p', 'firm.ua', 'node/1', 'n8n-5', 'qualified', ?, ?, ?)",
        (NOW.isoformat(), NOW.isoformat(), result().model_dump_json()),
    )
    conn.execute(
        "INSERT INTO model_calls (run_id, key, model, prompt_version, attempt, outcome, "
        "input_tokens, output_tokens, duration_ms, cost_usd, answer, created_at) "
        "VALUES ('n8n-5', 'firm.ua', 'm', 'v1', 1, 'ok', 1, 1, 1, 0.0, '{}', ?)",
        (NOW.isoformat(),),
    )
    conn.commit()
    conn.close()
    store = SqliteStore.open(path)
    review = store.run_review("n8n-5")
    store.close()
    assert review is not None
    assert [found.key for found in review.results] == ["firm.ua"]
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT call FROM model_calls").fetchall() == [(1,)]
    conn.close()


def test_every_run_keeps_its_decisions(store: SqliteStore) -> None:
    later = NOW + timedelta(hours=2)
    store.save(result(), profile="p", run_id="r1", recheck_after=NOW)
    store.save(
        result(status="rejected").model_copy(update={"checked_at": later}),
        profile="p",
        run_id="r2",
        recheck_after=later,
    )
    first = store.run_review("r1")
    assert first is not None
    assert [found.status for found in first.results] == ["qualified"]
    assert store.latest_runs(2) == ["r2", "r1"]
    assert store.counts()["qualified"] == 0  # the latest check of each firm counts


def test_a_firm_saved_twice_in_one_run_is_one_decision(store: SqliteStore) -> None:
    for status in ("qualified", "rejected"):
        store.save(result(status=status), profile="p", run_id="r1", recheck_after=NOW)
    review = store.run_review("r1")
    assert review is not None
    assert [found.status for found in review.results] == ["rejected"]


def test_recheck_makes_stored_firms_due_and_keeps_their_history(store: SqliteStore) -> None:
    later = NOW + timedelta(days=90)
    for profile in ("a", "b"):
        store.save(result(), profile=profile, run_id="r1", recheck_after=later)
    assert store.make_due(now=NOW, profile="a") == 1
    found_a, found_b = store.find("a", "firm.ua"), store.find("b", "firm.ua")
    assert found_a is not None
    assert found_b is not None
    assert (found_a.recheck_after, found_b.recheck_after) == (NOW, later)
    assert store.make_due(now=NOW) == 2
    assert store.run_review("r1") is not None


def test_do_not_contact_forgets_the_firms_history_and_model_answers(store: SqliteStore) -> None:
    store.save(result(), profile="p", run_id="r1", recheck_after=NOW)
    store.record_call(call("r1"))
    store.suppress("firm.ua", note="", now=NOW)
    assert store.run_review("r1") is None
    assert store.run_cost("r1") == (0, 0, 0.0)


def test_a_model_call_keeps_which_of_the_firms_calls_it_was(tmp_path: Path) -> None:
    path = tmp_path / "radar.sqlite3"
    store = SqliteStore.open(path)
    for number in (1, 2, 3):
        store.record_call(call("r1", call_number=number))
    store.close()
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT call FROM model_calls ORDER BY id").fetchall() == [(1,), (2,), (3,)]
    conn.close()


def snapshot(run_id: str, key: str = "firm.ua", *, hours: int = 0) -> Snapshot:
    site = Site(
        url=f"https://{key}/",
        key=key,
        pages=(
            Page(f"https://{key}/", "<html><body>Первинні документи вручну</body></html>"),
            Page(f"https://{key}/kontakty", "<p>info@" + key + "</p>"),
        ),
    )
    return Snapshot(
        run_id=run_id,
        profile="p",
        key=key,
        candidate=make_candidate(website=key),
        site=site,
        saved_at=NOW + timedelta(hours=hours),
    )


def label(key: str = "firm.ua", run_id: str = "r1", *, is_lead: bool = True) -> Label:
    return Label(profile="p", key=key, run_id=run_id, is_lead=is_lead, note="так", labelled_at=NOW)


def checked(store: SqliteStore, run_id: str, key: str = "firm.ua", *, hours: int = 0) -> None:
    """A firm checked in a run, with the pages it was judged on."""
    stored = result(key).model_copy(update={"checked_at": NOW + timedelta(hours=hours)})
    store.save(stored, profile="p", run_id=run_id, recheck_after=NOW)
    store.save_snapshot(snapshot(run_id, key, hours=hours))


def test_saved_pages_come_back_as_they_were_read(store: SqliteStore) -> None:
    checked(store, "r1")
    store.save_labels([label()], cleared=[])
    [(found_label, found)] = store.labelled_snapshots()
    assert found_label == label()
    assert found == snapshot("r1")
    assert store.counts()["saved_pages"] == 1


def test_only_the_latest_runs_keep_their_pages_and_labelled_pages_stay(
    store: SqliteStore,
) -> None:
    checked(store, "r1", "kept.ua")
    checked(store, "r1", "dropped.ua")
    store.save_labels([label("kept.ua")], cleared=[])
    newer = [f"r{number}" for number in range(2, SNAPSHOT_RUNS_KEPT + 2)]
    for hours, run_id in enumerate(newer, start=1):
        checked(store, run_id, "dropped.ua", hours=hours)
    assert store.snapshot_runs() == [*reversed(newer), "r1"]
    [(_, kept)] = store.labelled_snapshots()
    assert kept is not None
    assert kept.key == "kept.ua"
    assert store.counts()["saved_pages"] == SNAPSHOT_RUNS_KEPT + 1


def test_saving_the_same_firm_again_in_a_run_keeps_one_copy(store: SqliteStore) -> None:
    checked(store, "r1")
    store.save_snapshot(snapshot("r1", hours=1))
    assert store.counts()["saved_pages"] == 1


def test_a_label_must_name_a_firm_its_run_checked_and_none_is_kept_otherwise(
    store: SqliteStore,
) -> None:
    checked(store, "r1")
    unknown = label("other.ua")
    with pytest.raises(UnknownCheckError, match=r"run r1 did not check other\.ua") as raised:
        store.save_labels([label(), unknown], cleared=[])
    assert raised.value.label == unknown
    assert store.labels() == []
    with pytest.raises(UnknownCheckError):
        store.save_labels([label(run_id="r2")], cleared=[])


def test_a_label_is_replaced_by_a_later_one_and_can_be_cleared(store: SqliteStore) -> None:
    checked(store, "r1")
    checked(store, "r2", hours=1)
    checked(store, "r2", "other.ua", hours=1)
    store.save_labels([label(), label("other.ua", "r2")], cleared=[])
    changed = label(run_id="r2", is_lead=False)
    store.save_labels([changed], cleared=[("p", "other.ua")])
    assert store.labels() == [changed]
    assert store.counts()["labels"] == 1


def test_labels_are_paired_with_the_decision_of_their_run_or_of_a_named_run(
    store: SqliteStore,
) -> None:
    checked(store, "r1")
    store.save(
        result(status="rejected").model_copy(update={"checked_at": NOW + timedelta(hours=1)}),
        profile="p",
        run_id="r2",
        recheck_after=NOW,
    )
    store.save_labels([label()], cleared=[])
    [(_, own)] = store.labelled_checks()
    [(_, later)] = store.labelled_checks("r2")
    [(_, missing)] = store.labelled_checks("r3")
    assert own is not None
    assert later is not None
    assert (own.status, later.status, missing) == ("qualified", "rejected", None)


def test_a_run_lists_its_decisions_with_their_profiles(store: SqliteStore) -> None:
    checked(store, "r1", "b.ua")
    checked(store, "r1", "a.ua")
    checked(store, "r2", "c.ua", hours=1)
    assert [(check.profile, check.result.key) for check in store.checks_of("r1")] == [
        ("p", "a.ua"),
        ("p", "b.ua"),
    ]
    assert store.checks_of("none") == []


def test_do_not_contact_forgets_saved_pages_and_labels(store: SqliteStore) -> None:
    checked(store, "r1")
    store.save_labels([label()], cleared=[])
    store.suppress("firm.ua", note="", now=NOW)
    assert store.labelled_snapshots() == []
    assert (store.counts()["saved_pages"], store.counts()["labels"]) == (0, 0)


def test_a_version_2_database_gets_the_tables_for_pages_and_labels(tmp_path: Path) -> None:
    path = tmp_path / "radar.sqlite3"
    conn = sqlite3.connect(path)
    for number, script in enumerate(MIGRATIONS[:2], start=1):
        conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
    conn.close()
    store = SqliteStore.open(path)
    try:
        checked(store, "r1")
        store.save_labels([label()], cleared=[])
        assert [found.key for found, _ in store.labelled_snapshots()] == ["firm.ua"]
    finally:
        store.close()
