"""The learning step's records, on the service's database: the reviewer's decisions, what happened
to the leads in Airtable, and the lesson sets with the test that decided whether each was used.
store.py owns the connection and the tables the decisions are made from, and reads the active
lesson set for the prompt.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict
from datetime import datetime
from typing import Protocol, cast

from lead_radar.contracts import (
    LeadResult,
    Lesson,
    LessonSet,
    LessonSetStatus,
    LessonSource,
    LessonTest,
    Outcome,
    Review,
)


class Database(Protocol):
    def transaction(self) -> AbstractContextManager[sqlite3.Connection]: ...


class LearningStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    # --- reviews ------------------------------------------------------------------------------

    def save_review(self, review: Review) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO reviews
                    (run_id, profile, key, model, reviewed_at, cost_usd, result_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (run_id, profile, key) DO UPDATE SET
                    model = excluded.model, reviewed_at = excluded.reviewed_at,
                    cost_usd = excluded.cost_usd, result_json = excluded.result_json
                """,
                (
                    review.run_id,
                    review.profile,
                    review.key,
                    review.model,
                    review.reviewed_at.isoformat(),
                    review.cost_usd,
                    review.result.model_dump_json(),
                ),
            )

    def reviews(self, profile: str) -> list[Review]:
        """Every review for a profile, the oldest first."""
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM reviews WHERE profile = ? ORDER BY reviewed_at, key", (profile,)
            ).fetchall()
        return [_review(row) for row in rows]

    # --- outcomes -----------------------------------------------------------------------------

    def replace_outcomes(
        self, profile: str, stages: Sequence[tuple[str, str]], *, now: datetime
    ) -> None:
        """The profile's outcomes become exactly `stages`, (key, stage) pairs: a lead whose Stage
        was cleared in Airtable has no outcome any more. A stage that did not change keeps the
        time it was first seen."""
        sent = dict(stages)  # a key sent twice keeps its last stage
        with self._db.transaction() as conn:
            stored = {
                str(row["key"]): str(row["stage"])
                for row in conn.execute(
                    "SELECT key, stage FROM outcomes WHERE profile = ?", (profile,)
                )
            }
            conn.executemany(
                "DELETE FROM outcomes WHERE profile = ? AND key = ?",
                [(profile, key) for key, stage in stored.items() if sent.get(key) != stage],
            )
            conn.executemany(
                "INSERT INTO outcomes (profile, key, stage, seen_at) VALUES (?, ?, ?, ?)",
                [
                    (profile, key, stage, now.isoformat())
                    for key, stage in sent.items()
                    if stored.get(key) != stage
                ],
            )

    def outcomes(self, profile: str) -> list[Outcome]:
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM outcomes WHERE profile = ? ORDER BY key", (profile,)
            ).fetchall()
        return [
            Outcome(
                row["profile"], row["key"], row["stage"], datetime.fromisoformat(row["seen_at"])
            )
            for row in rows
        ]

    # --- lesson sets --------------------------------------------------------------------------

    def save_lesson_set(
        self,
        profile: str,
        run_id: str,
        lessons: Sequence[Lesson],
        *,
        status: LessonSetStatus,
        test: LessonTest | None,
        now: datetime,
    ) -> LessonSet:
        """Store a lesson set, in one transaction with what it replaces: an active one
        replaces the set in use, and any new set replaces the sets still waiting for a test
        (only the newest set is ever tested again)."""
        with self._db.transaction() as conn:
            replaced = ("active", "pending") if status == "active" else ("pending",)
            marks = ", ".join("?" for _ in replaced)  # placeholders only; the values are bound
            conn.execute(
                f"UPDATE lesson_sets SET status = 'replaced' "  # noqa: S608
                f"WHERE profile = ? AND status IN ({marks})",
                (profile, *replaced),
            )
            cursor = conn.execute(
                "INSERT INTO lesson_sets (profile, run_id, created_at, status, lessons_json, "
                "test_json) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    profile,
                    run_id,
                    now.isoformat(),
                    status,
                    json.dumps([asdict(lesson) for lesson in lessons], ensure_ascii=False),
                    None if test is None else json.dumps(asdict(test), ensure_ascii=False),
                ),
            )
            set_id = cursor.lastrowid
        if set_id is None:
            raise sqlite3.DatabaseError("the lesson set was stored without an id")
        return LessonSet(set_id, profile, run_id, now, status, tuple(lessons), test)

    def lesson_sets(self, profile: str, *, limit: int = 20) -> list[LessonSet]:
        """A profile's lesson sets, the newest first."""
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM lesson_sets WHERE profile = ? ORDER BY id DESC LIMIT ?",
                (profile, limit),
            ).fetchall()
        return [_lesson_set(row) for row in rows]

    def active_set(self, profile: str) -> LessonSet | None:
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM lesson_sets WHERE profile = ? AND status = 'active' "
                "ORDER BY id DESC LIMIT 1",
                (profile,),
            ).fetchone()
        return None if row is None else _lesson_set(row)

    def turn_off(self, profile: str) -> LessonSet | None:
        """Stop showing the profile's lessons; the set that was in use, or None."""
        active = self.active_set(profile)
        if active is None:
            return None
        with self._db.transaction() as conn:
            conn.execute("UPDATE lesson_sets SET status = 'off' WHERE id = ?", (active.id,))
        return active


def _review(row: sqlite3.Row) -> Review:
    return Review(
        run_id=row["run_id"],
        profile=row["profile"],
        key=row["key"],
        model=row["model"],
        result=LeadResult.model_validate_json(row["result_json"]),
        cost_usd=row["cost_usd"],
        reviewed_at=datetime.fromisoformat(row["reviewed_at"]),
    )


def _lesson_set(row: sqlite3.Row) -> LessonSet:
    lessons = tuple(
        Lesson(
            text=str(item["text"]),
            source=cast("LessonSource", item["source"]),
            key=item.get("key"),
            run_id=item.get("run_id"),
        )
        for item in json.loads(row["lessons_json"])
    )
    test = None if row["test_json"] is None else LessonTest(**json.loads(row["test_json"]))
    return LessonSet(
        id=int(row["id"]),
        profile=row["profile"],
        run_id=row["run_id"],
        created_at=datetime.fromisoformat(row["created_at"]),
        status=cast("LessonSetStatus", row["status"]),
        lessons=lessons,
        test=test,
    )
