from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from lead_radar.contracts import LeadResult, Lesson, Lessons, LessonTest, Review
from lead_radar.learning_store import LearningStore
from lead_radar.lessons import QUOTE_LESSON
from lead_radar.migrations import MIGRATIONS
from lead_radar.store import SNAPSHOT_RUNS_KEPT, SqliteStore
from tests.conftest import NOW
from tests.test_store import call, checked, result

LESSON = Lesson("A law firm: you qualified it (score 74).", "review", "firm.ua", "r1")
OTHER = Lesson("An agency: you rejected it (score 40).", "review", "other.ua", "r1")
TEST = LessonTest(firms=6, mistakes_in_use=2, mistakes_new=1, kept=True, why="better")


def review(key: str = "firm.ua", run_id: str = "r1", *, hours: int = 0) -> Review:
    decided = result(key, "rejected")
    return Review(
        run_id, "p", key, "openai:gpt-6.2-sol", decided, 0.02, NOW + timedelta(hours=hours)
    )


def test_a_review_is_kept_once_per_firm_and_run_the_later_one_winning(store: SqliteStore) -> None:
    learning = LearningStore(store)
    learning.save_review(review())
    later = replace(review(hours=1), result=result("firm.ua", "qualified"), cost_usd=0.03)
    learning.save_review(later)
    learning.save_review(review("other.ua", hours=2))
    found = learning.reviews("p")
    assert [(each.key, each.result.status) for each in found] == [
        ("firm.ua", "qualified"),
        ("other.ua", "rejected"),
    ]
    assert found[0] == later
    assert learning.reviews("other-profile") == []


def test_outcomes_become_what_airtable_holds_now(store: SqliteStore) -> None:
    learning = LearningStore(store)
    learning.replace_outcomes("p", [("a.ua", "Meeting"), ("b.ua", "Not a fit")], now=NOW)
    later = NOW + timedelta(days=1)
    learning.replace_outcomes(
        "p", [("a.ua", "Meeting"), ("c.ua", "Meeting"), ("c.ua", "Not a fit")], now=later
    )
    found = {each.key: (each.stage, each.seen_at) for each in learning.outcomes("p")}
    # an unchanged stage keeps the time it was first seen, a cleared one is gone,
    # and a key sent twice keeps its last stage
    assert found == {"a.ua": ("Meeting", NOW), "c.ua": ("Not a fit", later)}
    learning.replace_outcomes("p", [], now=later)
    assert learning.outcomes("p") == []


def test_an_active_set_replaces_the_one_in_use_and_the_one_that_waited(
    store: SqliteStore,
) -> None:
    learning = LearningStore(store)
    first = learning.save_lesson_set("p", "r1", [LESSON], status="active", test=None, now=NOW)
    waiting = learning.save_lesson_set(
        "p", "r2", [OTHER], status="pending", test=None, now=NOW + timedelta(hours=1)
    )
    second = learning.save_lesson_set(
        "p", "r3", [OTHER, LESSON], status="active", test=TEST, now=NOW + timedelta(hours=2)
    )
    assert learning.active_set("p") == second
    assert [(each.id, each.status) for each in learning.lesson_sets("p")] == [
        (second.id, "active"),
        (waiting.id, "replaced"),
        (first.id, "replaced"),
    ]
    assert learning.lesson_sets("p", limit=1) == [second]
    assert store.active_lessons("p") == Lessons(second.id, (OTHER.text, LESSON.text))
    assert store.active_lessons("other-profile") is None


def test_turning_lessons_off_leaves_the_prompt_as_it_was(store: SqliteStore) -> None:
    learning = LearningStore(store)
    assert learning.turn_off("p") is None
    in_use = learning.save_lesson_set("p", "r1", [LESSON], status="active", test=TEST, now=NOW)
    assert learning.turn_off("p") == in_use
    assert learning.active_set("p") is None
    assert store.active_lessons("p") is None
    assert [each.status for each in learning.lesson_sets("p")] == ["off"]


def test_a_set_with_no_lessons_shows_none(store: SqliteStore) -> None:
    LearningStore(store).save_lesson_set("p", "r1", [], status="active", test=None, now=NOW)
    assert store.active_lessons("p") is None


def test_do_not_contact_forgets_the_reviews_outcomes_and_lessons_of_a_firm(
    store: SqliteStore,
) -> None:
    learning = LearningStore(store)
    checked(store, "r1")
    learning.save_review(review())
    learning.save_review(review("other.ua"))
    learning.replace_outcomes("p", [("firm.ua", "Meeting"), ("other.ua", "Meeting")], now=NOW)
    check = Lesson(QUOTE_LESSON, "check")
    kept = learning.save_lesson_set("p", "r1", [check, LESSON, OTHER], status="active",
                                    test=TEST, now=NOW)  # fmt: skip
    only_this = learning.save_lesson_set("p", "r1", [LESSON], status="not kept", test=TEST,
                                         now=NOW)  # fmt: skip
    store.suppress("firm.ua", note="", now=NOW)
    assert [each.key for each in learning.reviews("p")] == ["other.ua"]
    assert [each.key for each in learning.outcomes("p")] == ["other.ua"]
    by_id = {each.id: each for each in learning.lesson_sets("p")}
    assert by_id[kept.id].lessons == (check, OTHER)
    assert by_id[kept.id].test == TEST
    assert by_id[only_this.id].lessons == ()
    assert store.active_lessons("p") == Lessons(kept.id, (QUOTE_LESSON, OTHER.text))


def test_pages_a_review_points_at_are_kept_past_the_latest_runs(store: SqliteStore) -> None:
    checked(store, "r1", "reviewed.ua")
    checked(store, "r1", "dropped.ua")
    LearningStore(store).save_review(review("reviewed.ua"))
    for hours in range(1, SNAPSHOT_RUNS_KEPT + 1):
        checked(store, f"r{hours + 1}", "new.ua", hours=hours)
    assert store.snapshot("r1", "p", "reviewed.ua") is not None
    assert store.snapshot("r1", "p", "dropped.ua") is None


def test_a_firms_pages_and_decision_are_found_by_run_and_the_newest_pages_by_firm(
    store: SqliteStore,
) -> None:
    checked(store, "r1")
    checked(store, "r2", hours=1)
    newest = store.latest_snapshot("p", "firm.ua")
    assert newest is not None
    assert newest.run_id == "r2"
    first = store.snapshot("r1", "p", "firm.ua")
    assert first is not None
    assert first.saved_at == NOW
    assert store.snapshot("r1", "other-profile", "firm.ua") is None
    assert store.latest_snapshot("p", "none.ua") is None
    decided = store.check("r1", "p", "firm.ua")
    assert isinstance(decided, LeadResult)
    assert decided.status == "qualified"
    assert store.check("r3", "p", "firm.ua") is None


def test_answers_that_did_not_parse_are_counted_and_failed_calls_are_not_answers(
    store: SqliteStore,
) -> None:
    for number, outcome in enumerate(("ok", "ok", "invalid", "error"), start=1):
        store.record_call(replace(call("r1", call_number=number), outcome=outcome))
    store.record_call(call("r2"))
    assert store.answer_counts("r1") == (3, 1)
    assert store.answer_counts("none") == (0, 0)


def test_a_run_cost_can_be_read_for_one_firm(store: SqliteStore) -> None:
    store.record_call(call("r1"))
    store.record_call(call("r1", call_number=2))
    store.record_call(call("r1", key="other.ua"))
    assert store.run_cost("r1", "firm.ua") == (200, 20, 0.002)
    assert store.run_cost("r1") == (300, 30, 0.003)


def test_a_version_3_database_gets_the_tables_for_learning(tmp_path: Path) -> None:
    path = tmp_path / "radar.sqlite3"
    conn = sqlite3.connect(path)
    for number, script in enumerate(MIGRATIONS[:3], start=1):
        conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
    conn.close()
    store = SqliteStore.open(path)
    try:
        checked(store, "r1")
        learning = LearningStore(store)
        learning.save_review(review())
        learning.save_lesson_set("p", "r1", [LESSON], status="active", test=None, now=NOW)
        assert [each.key for each in learning.reviews("p")] == ["firm.ua"]
        assert store.active_lessons("p") is not None
    finally:
        store.close()


def test_a_set_that_waited_for_a_test_is_replaced_by_the_next_set(store: SqliteStore) -> None:
    learning = LearningStore(store)
    waited = learning.save_lesson_set("p", "r1", [LESSON], status="pending", test=None, now=NOW)
    other = learning.save_lesson_set("q", "r1", [LESSON], status="pending", test=None, now=NOW)
    learning.save_lesson_set("p", "r2", [LESSON], status="not kept", test=TEST, now=NOW)
    later = learning.save_lesson_set("p", "r3", [OTHER], status="pending", test=None, now=NOW)
    learning.save_lesson_set("p", "r4", [LESSON], status="active", test=TEST, now=NOW)
    status = {each.id: each.status for each in learning.lesson_sets("p")}
    assert (status[waited.id], status[later.id]) == ("replaced", "replaced")
    assert [each.status for each in learning.lesson_sets("q")] == ["pending"]
    assert other.id not in status


def test_upgrading_marks_the_sets_0_6_0_left_waiting(tmp_path: Path) -> None:
    path = tmp_path / "radar.sqlite3"
    conn = sqlite3.connect(path)
    for number, script in enumerate(MIGRATIONS[:4], start=1):
        conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
    rows = [("p", "pending"), ("p", "active"), ("p", "pending"), ("q", "pending")]
    conn.executemany(
        "INSERT INTO lesson_sets (profile, run_id, created_at, status, lessons_json) "
        "VALUES (?, 'r1', '2026-12-18T09:04:29+00:00', ?, '[]')",
        rows,
    )
    conn.commit()
    conn.close()
    SqliteStore.open(path).close()
    with closing(sqlite3.connect(path)) as after:
        found = after.execute("SELECT profile, status FROM lesson_sets ORDER BY id").fetchall()
    # the newest set of each profile keeps its status, even when it waits
    assert found == [("p", "replaced"), ("p", "active"), ("p", "pending"), ("q", "pending")]
