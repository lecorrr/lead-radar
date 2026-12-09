"""SQLite: which firms were checked and when to look at them again, the do-not-contact list, and a
trace of every model call (model, prompt version, tokens, time, cost, the raw answer).

Schema changes are numbered migrations: PRAGMA user_version counts the ones that ran, and a
migration that shipped is never edited; a change is a new one at the end.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from lead_radar.contracts import CallTotals, LeadResult, RunReview

MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE firms (
        profile TEXT NOT NULL,
        key TEXT NOT NULL,
        source_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('qualified', 'rejected')),
        checked_at TEXT NOT NULL,
        recheck_after TEXT NOT NULL,
        result_json TEXT NOT NULL,
        PRIMARY KEY (profile, key)
    );
    CREATE TABLE do_not_contact (
        key TEXT PRIMARY KEY,
        added_at TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE model_calls (
        id INTEGER PRIMARY KEY,
        run_id TEXT NOT NULL,
        key TEXT NOT NULL,
        model TEXT NOT NULL,
        prompt_version TEXT NOT NULL,
        attempt INTEGER NOT NULL,
        outcome TEXT NOT NULL CHECK (outcome IN ('ok', 'invalid', 'error')),
        input_tokens INTEGER NOT NULL,
        output_tokens INTEGER NOT NULL,
        duration_ms INTEGER NOT NULL,
        cost_usd REAL,
        answer TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX model_calls_by_run ON model_calls (run_id);
    """,
    # 0.3.0: every run's decisions are kept (firms holds only the latest per firm), so a past
    # run can be reviewed and two runs compared; a model call says which of a firm's calls it was.
    """
    CREATE TABLE checks (
        run_id TEXT NOT NULL,
        profile TEXT NOT NULL,
        key TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('qualified', 'rejected')),
        checked_at TEXT NOT NULL,
        result_json TEXT NOT NULL,
        PRIMARY KEY (run_id, profile, key)
    );
    INSERT INTO checks (run_id, profile, key, status, checked_at, result_json)
        SELECT run_id, profile, key, status, checked_at, result_json FROM firms;
    ALTER TABLE model_calls ADD COLUMN call INTEGER NOT NULL DEFAULT 1;
    """,
)

CallOutcome = Literal["ok", "invalid", "error"]


class StoreError(Exception):
    """The database is unusable, for example newer than this code."""


@dataclass(frozen=True, slots=True)
class StoredFirm:
    profile: str
    key: str
    source_id: str
    run_id: str
    checked_at: datetime
    recheck_after: datetime
    result: LeadResult


@dataclass(frozen=True, slots=True)
class ModelCall:
    run_id: str
    key: str
    model: str
    prompt_version: str
    attempt: int
    outcome: CallOutcome
    input_tokens: int
    output_tokens: int
    duration_ms: int
    cost_usd: float | None
    answer: str
    created_at: datetime
    call: int = 1  # which of the firm's calls: 1 to the model_calls setting


@dataclass(frozen=True, slots=True)
class Suppressed:
    key: str
    added_at: datetime
    note: str


class SqliteStore:
    def __init__(self, path: Path | str) -> None:
        self._path = str(path)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row

    @classmethod
    def open(cls, path: Path | str) -> SqliteStore:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        store = cls(path)
        try:
            store.migrate()
        except BaseException:
            store.close()
            raise
        return store

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock, self._conn:
            yield self._conn

    def migrate(self) -> int:
        """Run the migrations this database has not had; returns how many ran."""
        with self._lock:
            current = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
            if current > len(MIGRATIONS):
                raise StoreError(
                    f"{self._path} has schema version {current}; this code knows {len(MIGRATIONS)}"
                )
            for number in range(current + 1, len(MIGRATIONS) + 1):
                # user_version takes no bound parameter; the number is a trusted int.
                self._conn.executescript(
                    f"BEGIN;\n{MIGRATIONS[number - 1]}\nPRAGMA user_version = {number};\nCOMMIT;"
                )
            return len(MIGRATIONS) - current

    def find(self, profile: str, key: str) -> StoredFirm | None:
        """The last check of a site for a profile; each profile judges a firm on its own."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM firms WHERE profile = ? AND key = ?", (profile, key)
            ).fetchone()
        if row is None:
            return None
        return StoredFirm(
            profile=row["profile"],
            key=row["key"],
            source_id=row["source_id"],
            run_id=row["run_id"],
            checked_at=datetime.fromisoformat(row["checked_at"]),
            recheck_after=datetime.fromisoformat(row["recheck_after"]),
            result=LeadResult.model_validate_json(row["result_json"]),
        )

    def save(
        self, result: LeadResult, *, profile: str, run_id: str, recheck_after: datetime
    ) -> None:
        if result.status == "skipped":
            raise ValueError("a skipped firm was not checked, so it is not stored")
        with self._transaction() as conn:
            conn.execute(
                """
                INSERT INTO firms (profile, key, source_id, run_id, status, checked_at,
                                   recheck_after, result_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (profile, key) DO UPDATE SET
                    source_id = excluded.source_id, run_id = excluded.run_id,
                    status = excluded.status, checked_at = excluded.checked_at,
                    recheck_after = excluded.recheck_after, result_json = excluded.result_json
                """,
                (
                    profile,
                    result.key,
                    result.source_id,
                    run_id,
                    result.status,
                    result.checked_at.isoformat(),
                    recheck_after.isoformat(),
                    result.model_dump_json(),
                ),
            )
            conn.execute(
                """
                INSERT INTO checks (run_id, profile, key, status, checked_at, result_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (run_id, profile, key) DO UPDATE SET
                    status = excluded.status, checked_at = excluded.checked_at,
                    result_json = excluded.result_json
                """,
                (
                    run_id,
                    profile,
                    result.key,
                    result.status,
                    result.checked_at.isoformat(),
                    result.model_dump_json(),
                ),
            )

    def make_due(self, *, now: datetime, profile: str | None = None) -> int:
        """Let the next run check stored firms again, all of them or one profile's, keeping
        their history and the do-not-contact list. Returns how many firms became due."""
        with self._transaction() as conn:
            if profile is None:
                cursor = conn.execute("UPDATE firms SET recheck_after = ?", (now.isoformat(),))
            else:
                cursor = conn.execute(
                    "UPDATE firms SET recheck_after = ? WHERE profile = ?",
                    (now.isoformat(), profile),
                )
        return int(cursor.rowcount)

    def is_suppressed(self, *keys: str) -> bool:
        if not keys:
            return False
        marks = ", ".join("?" for _ in keys)  # placeholders only; the keys are bound
        with self._transaction() as conn:
            row = conn.execute(
                f"SELECT 1 FROM do_not_contact WHERE key IN ({marks}) LIMIT 1",  # noqa: S608
                keys,
            ).fetchone()
        return row is not None

    def suppress(self, key: str, *, note: str, now: datetime) -> int:
        """Put a firm on the do-not-contact list and delete what is stored about it: its latest
        check, its history and the model's answers about it.

        Returns the number of latest checks deleted, one per profile that had checked it.
        """
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO do_not_contact (key, added_at, note) VALUES (?, ?, ?) "
                "ON CONFLICT (key) DO UPDATE SET note = excluded.note",
                (key, now.isoformat(), note),
            )
            deleted = conn.execute("DELETE FROM firms WHERE key = ?", (key,)).rowcount
            conn.execute("DELETE FROM checks WHERE key = ?", (key,))
            conn.execute("DELETE FROM model_calls WHERE key = ?", (key,))
        return int(deleted)

    def unsuppress(self, key: str) -> bool:
        with self._transaction() as conn:
            return conn.execute("DELETE FROM do_not_contact WHERE key = ?", (key,)).rowcount > 0

    def suppressed(self) -> list[Suppressed]:
        with self._transaction() as conn:
            rows = conn.execute("SELECT * FROM do_not_contact ORDER BY key").fetchall()
        return [
            Suppressed(row["key"], datetime.fromisoformat(row["added_at"]), row["note"])
            for row in rows
        ]

    def record_call(self, call: ModelCall) -> None:
        with self._transaction() as conn:
            conn.execute(
                """
                INSERT INTO model_calls (run_id, key, model, prompt_version, call, attempt,
                    outcome, input_tokens, output_tokens, duration_ms, cost_usd, answer,
                    created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    call.run_id,
                    call.key,
                    call.model,
                    call.prompt_version,
                    call.call,
                    call.attempt,
                    call.outcome,
                    call.input_tokens,
                    call.output_tokens,
                    call.duration_ms,
                    call.cost_usd,
                    call.answer,
                    call.created_at.isoformat(),
                ),
            )

    def run_cost(self, run_id: str) -> tuple[int, int, float]:
        """Tokens in, tokens out and USD spent by the model calls of one run."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0), "
                "COALESCE(SUM(cost_usd), 0.0) FROM model_calls WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return int(row[0]), int(row[1]), float(row[2])

    def latest_runs(self, limit: int) -> list[str]:
        """The ids of the runs that stored decisions, the newest first."""
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT run_id FROM checks GROUP BY run_id ORDER BY MAX(checked_at) DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [str(row[0]) for row in rows]

    def run_review(self, run_id: str | None = None) -> RunReview | None:
        """What one run decided (the latest run unless one is named), the model's own fit per
        firm and what its calls cost; None when the run stored nothing."""
        with self._transaction() as conn:
            if run_id is None:
                latest = conn.execute(
                    "SELECT run_id FROM checks ORDER BY checked_at DESC LIMIT 1"
                ).fetchone()
                if latest is None:
                    return None
                run_id = str(latest[0])
            rows = conn.execute("SELECT result_json FROM checks WHERE run_id = ?", (run_id,))
            results = tuple(LeadResult.model_validate_json(row[0]) for row in rows)
            answers = conn.execute(
                "SELECT key, answer FROM model_calls WHERE run_id = ? AND outcome = 'ok' "
                "ORDER BY id",
                (run_id,),
            ).fetchall()
            totals = conn.execute(
                "SELECT outcome, COUNT(*), COALESCE(SUM(input_tokens), 0), "
                "COALESCE(SUM(output_tokens), 0), SUM(cost_usd), AVG(duration_ms) "
                "FROM model_calls WHERE run_id = ? GROUP BY outcome ORDER BY outcome",
                (run_id,),
            ).fetchall()
        if not results:
            return None
        fits = {str(key): fit for key, answer in answers if (fit := _fit_score(answer)) is not None}
        calls = tuple(
            CallTotals(
                outcome=str(row[0]),
                calls=int(row[1]),
                input_tokens=int(row[2]),
                output_tokens=int(row[3]),
                cost_usd=None if row[4] is None else float(row[4]),
                average_ms=float(row[5] or 0),
            )
            for row in totals
        )
        return RunReview(run_id=run_id, results=results, fits=fits, calls=calls)

    def counts(self) -> dict[str, int]:
        with self._transaction() as conn:
            firms = dict(conn.execute("SELECT status, COUNT(*) FROM firms GROUP BY status"))
            calls = conn.execute("SELECT COUNT(*) FROM model_calls").fetchone()[0]
            blocked = conn.execute("SELECT COUNT(*) FROM do_not_contact").fetchone()[0]
        return {
            "qualified": int(firms.get("qualified", 0)),
            "rejected": int(firms.get("rejected", 0)),
            "do_not_contact": int(blocked),
            "model_calls": int(calls),
        }


def _fit_score(answer: str) -> int | None:
    """The fit score in a model answer that passed its checks, if it has one."""
    try:
        data = json.loads(answer)
    except ValueError:
        return None
    fit = data.get("fit_score") if isinstance(data, dict) else None
    return fit if isinstance(fit, int) and not isinstance(fit, bool) else None
