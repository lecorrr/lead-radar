"""SQLite: which firms were checked and when to look at them again, the do-not-contact list, a
trace of every model call (model, prompt version, tokens, time, cost, the raw answer), the pages
each firm was judged on, a person's labels, and the lessons in use. The schema is in
migrations.py; the learning step's records (reviews, outcomes, lesson sets) are written through
learning_store.py on the same database.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import zlib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, cast

from lead_radar.contracts import (
    CallTotals,
    Candidate,
    Label,
    LeadResult,
    Lessons,
    Page,
    RunReview,
    Site,
    Snapshot,
)
from lead_radar.migrations import MIGRATIONS

# Saved pages are kept for this many of the latest runs, and for as long as a label points at
# them. HTML compresses about tenfold, so a firm's pages take tens of kilobytes.
SNAPSHOT_RUNS_KEPT = 5

CallOutcome = Literal["ok", "invalid", "error"]


class StoreError(Exception):
    """The database is unusable, for example newer than this code."""


class UnknownCheckError(StoreError):
    """A label names a firm that the run it came from did not check."""

    def __init__(self, label: Label) -> None:
        super().__init__(f"run {label.run_id} did not check {label.key} for {label.profile}")
        self.label = label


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


@dataclass(frozen=True, slots=True)
class StoredCheck:
    """One decision of one run, with the profile it was made for."""

    profile: str
    run_id: str
    result: LeadResult


@dataclass(frozen=True, slots=True)
class StoredAnswer:
    """An answer of the model that a decision was made from: which firm, which of its calls."""

    key: str
    call: int
    text: str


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

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """One transaction on this database, for the records kept beside these tables."""
        with self._transaction() as conn:
            yield conn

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
        check, its history, the model's answers about it, its saved pages, its label, its
        reviews, its Airtable outcome and the lessons drawn from it.

        Returns the number of latest checks deleted, one per profile that had checked it.
        """
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO do_not_contact (key, added_at, note) VALUES (?, ?, ?) "
                "ON CONFLICT (key) DO UPDATE SET note = excluded.note",
                (key, now.isoformat(), note),
            )
            deleted = conn.execute("DELETE FROM firms WHERE key = ?", (key,)).rowcount
            tables = ("checks", "model_calls", "snapshots", "labels", "reviews", "outcomes")
            for table in tables:
                # the table names are this tuple's constants; the key is bound
                conn.execute(f"DELETE FROM {table} WHERE key = ?", (key,))  # noqa: S608
            # and the lessons drawn from the firm; a lesson from the code checks has no key
            conn.execute(
                """
                UPDATE lesson_sets SET lessons_json = (
                    SELECT json_group_array(json(value)) FROM json_each(lesson_sets.lessons_json)
                    WHERE json_extract(value, '$.key') IS NOT ?
                )
                WHERE EXISTS (
                    SELECT 1 FROM json_each(lesson_sets.lessons_json)
                    WHERE json_extract(value, '$.key') = ?
                )
                """,
                (key, key),
            )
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

    def run_cost(self, run_id: str, key: str | None = None) -> tuple[int, int, float]:
        """Tokens in, tokens out and USD spent by the model calls of one run, or of one firm
        in it."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0), "
                "COALESCE(SUM(cost_usd), 0.0) FROM model_calls "
                "WHERE run_id = ? AND (? IS NULL OR key = ?)",
                (run_id, key, key),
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

    def checks_of(self, run_id: str) -> list[StoredCheck]:
        """Every decision a run stored, in the order they were made."""
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT profile, run_id, result_json FROM checks WHERE run_id = ? "
                "ORDER BY checked_at, key",
                (run_id,),
            ).fetchall()
        return [StoredCheck(row[0], row[1], LeadResult.model_validate_json(row[2])) for row in rows]

    def save_snapshot(self, snapshot: Snapshot) -> None:
        """Keep the pages a firm is judged on. The first page of a new run makes room: only the
        latest SNAPSHOT_RUNS_KEPT runs keep theirs, and pages a label points at are kept."""
        with self._transaction() as conn:
            known = conn.execute(
                "SELECT 1 FROM snapshots WHERE run_id = ? LIMIT 1", (snapshot.run_id,)
            ).fetchone()
            if known is None:
                conn.execute(
                    """
                    DELETE FROM snapshots
                    WHERE run_id NOT IN (
                        SELECT run_id FROM snapshots GROUP BY run_id
                        ORDER BY MAX(saved_at) DESC LIMIT ?
                    )
                    AND NOT EXISTS (
                        SELECT 1 FROM labels
                        WHERE labels.run_id = snapshots.run_id
                          AND labels.profile = snapshots.profile AND labels.key = snapshots.key
                    )
                    AND NOT EXISTS (
                        SELECT 1 FROM reviews
                        WHERE reviews.run_id = snapshots.run_id
                          AND reviews.profile = snapshots.profile AND reviews.key = snapshots.key
                    )
                    """,
                    (SNAPSHOT_RUNS_KEPT - 1,),
                )
            conn.execute(
                """
                INSERT INTO snapshots (run_id, profile, key, saved_at, candidate_json, site)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (run_id, profile, key) DO UPDATE SET
                    saved_at = excluded.saved_at, candidate_json = excluded.candidate_json,
                    site = excluded.site
                """,
                (
                    snapshot.run_id,
                    snapshot.profile,
                    snapshot.key,
                    snapshot.saved_at.isoformat(),
                    snapshot.candidate.model_dump_json(),
                    _pack_site(snapshot.site),
                ),
            )

    def snapshot(self, run_id: str, profile: str, key: str) -> Snapshot | None:
        """The pages a firm was judged on in one run."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM snapshots WHERE run_id = ? AND profile = ? AND key = ?",
                (run_id, profile, key),
            ).fetchone()
        return None if row is None else _snapshot(row)

    def latest_snapshot(self, profile: str, key: str) -> Snapshot | None:
        """The newest pages a firm was judged on, in any run."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM snapshots WHERE profile = ? AND key = ? "
                "ORDER BY saved_at DESC LIMIT 1",
                (profile, key),
            ).fetchone()
        return None if row is None else _snapshot(row)

    def check(self, run_id: str, profile: str, key: str) -> LeadResult | None:
        """One run's decision about one firm."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT result_json FROM checks WHERE run_id = ? AND profile = ? AND key = ?",
                (run_id, profile, key),
            ).fetchone()
        return None if row is None else LeadResult.model_validate_json(row[0])

    def answer_counts(self, run_id: str) -> tuple[int, int]:
        """The model's answers in a run, retries included, and how many did not parse; a call
        that failed brought no answer."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(outcome = 'invalid'), 0) FROM model_calls "
                "WHERE run_id = ? AND outcome IN ('ok', 'invalid')",
                (run_id,),
            ).fetchone()
        return int(row[0]), int(row[1])

    def calls_of(self, run_id: str) -> list[ModelCall]:
        """Every call to the model in a run, retries and failed calls included, in the order
        they were made."""
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT run_id, key, model, prompt_version, attempt, outcome, input_tokens, "
                "output_tokens, duration_ms, cost_usd, answer, created_at, call FROM model_calls "
                "WHERE run_id = ? ORDER BY id",
                (run_id,),
            ).fetchall()
        return [
            ModelCall(
                run_id=str(row[0]),
                key=str(row[1]),
                model=str(row[2]),
                prompt_version=str(row[3]),
                attempt=int(row[4]),
                outcome=cast("CallOutcome", str(row[5])),  # the table's CHECK allows no other
                input_tokens=int(row[6]),
                output_tokens=int(row[7]),
                duration_ms=int(row[8]),
                cost_usd=None if row[9] is None else float(row[9]),
                answer=str(row[10]),
                created_at=datetime.fromisoformat(str(row[11])),
                call=int(row[12]),
            )
            for row in rows
        ]

    def latest_call_run(self) -> str | None:
        """The run of the newest call to the model; None before the first."""
        with self._transaction() as conn:
            row = conn.execute("SELECT run_id FROM model_calls ORDER BY id DESC LIMIT 1").fetchone()
        return None if row is None else str(row[0])

    def answers_of(self, run_id: str) -> list[StoredAnswer]:
        """The answers a run's decisions were made from, by firm and call: each call's answer
        that parsed. A retried answer that did not parse, and a call that failed, brought none."""
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT key, call, answer FROM model_calls WHERE run_id = ? AND outcome = 'ok' "
                "ORDER BY key, call, id",
                (run_id,),
            ).fetchall()
        return [StoredAnswer(str(row[0]), int(row[1]), str(row[2])) for row in rows]

    def active_lessons(self, profile: str) -> Lessons | None:
        """The lessons the model is shown for a profile; None when no set is in use."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT id, lessons_json FROM lesson_sets WHERE profile = ? AND status = 'active' "
                "ORDER BY id DESC LIMIT 1",
                (profile,),
            ).fetchone()
        if row is None:
            return None
        texts = tuple(str(item["text"]) for item in json.loads(row[1]))
        return Lessons(int(row[0]), texts) if texts else None

    def snapshot_runs(self) -> list[str]:
        """The runs that still have saved pages, the newest first."""
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT run_id FROM snapshots GROUP BY run_id ORDER BY MAX(saved_at) DESC"
            ).fetchall()
        return [str(row[0]) for row in rows]

    def labels(self) -> list[Label]:
        with self._transaction() as conn:
            rows = conn.execute("SELECT * FROM labels ORDER BY profile, key").fetchall()
        return [_label(row) for row in rows]

    def save_labels(self, labels: Sequence[Label], *, cleared: Sequence[tuple[str, str]]) -> None:
        """Store labels and remove the (profile, key) pairs in `cleared`, all or nothing. A label
        must name a firm its run checked; UnknownCheckError says which one did not."""
        with self._transaction() as conn:
            for label in labels:
                # the WHERE also settles a parsing ambiguity of INSERT ... SELECT ... ON CONFLICT
                cursor = conn.execute(
                    """
                    INSERT INTO labels (profile, key, run_id, is_lead, note, labelled_at)
                    SELECT ?, ?, ?, ?, ?, ?
                    WHERE EXISTS (
                        SELECT 1 FROM checks WHERE run_id = ? AND profile = ? AND key = ?
                    )
                    ON CONFLICT (profile, key) DO UPDATE SET
                        run_id = excluded.run_id, is_lead = excluded.is_lead,
                        note = excluded.note, labelled_at = excluded.labelled_at
                    """,
                    (
                        label.profile,
                        label.key,
                        label.run_id,
                        int(label.is_lead),
                        label.note,
                        label.labelled_at.isoformat(),
                        label.run_id,
                        label.profile,
                        label.key,
                    ),
                )
                if cursor.rowcount == 0:
                    raise UnknownCheckError(label)
            conn.executemany("DELETE FROM labels WHERE profile = ? AND key = ?", cleared)

    def labelled_checks(self, run_id: str | None = None) -> list[tuple[Label, LeadResult | None]]:
        """Each label with the decision about its firm: the decision of the run the label came
        from, or of `run_id` when given; None when that run did not check the firm."""
        with self._transaction() as conn:
            rows = conn.execute(
                """
                SELECT labels.*, checks.result_json FROM labels
                LEFT JOIN checks ON checks.profile = labels.profile AND checks.key = labels.key
                    AND checks.run_id = COALESCE(?, labels.run_id)
                ORDER BY labels.profile, labels.key
                """,
                (run_id,),
            ).fetchall()
        return [
            (
                _label(row),
                None
                if row["result_json"] is None
                else LeadResult.model_validate_json(row["result_json"]),
            )
            for row in rows
        ]

    def labelled_snapshots(self) -> list[tuple[Label, Snapshot | None]]:
        """Each label with the pages its firm was judged on in the label's run; None when they
        are gone (a run before 0.5.0 saved none)."""
        with self._transaction() as conn:
            rows = conn.execute(
                """
                SELECT labels.*, snapshots.saved_at, snapshots.candidate_json, snapshots.site
                FROM labels
                LEFT JOIN snapshots ON snapshots.run_id = labels.run_id
                    AND snapshots.profile = labels.profile AND snapshots.key = labels.key
                ORDER BY labels.profile, labels.key
                """
            ).fetchall()
        return [(_label(row), _snapshot(row)) for row in rows]

    def counts(self) -> dict[str, int]:
        with self._transaction() as conn:
            firms = dict(conn.execute("SELECT status, COUNT(*) FROM firms GROUP BY status"))
            calls = conn.execute("SELECT COUNT(*) FROM model_calls").fetchone()[0]
            blocked = conn.execute("SELECT COUNT(*) FROM do_not_contact").fetchone()[0]
            labels = conn.execute("SELECT COUNT(*) FROM labels").fetchone()[0]
            saved = conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
        return {
            "qualified": int(firms.get("qualified", 0)),
            "rejected": int(firms.get("rejected", 0)),
            "do_not_contact": int(blocked),
            "model_calls": int(calls),
            "labels": int(labels),
            "saved_pages": int(saved),
        }


def _pack_site(site: Site) -> bytes:
    """A site's pages as compressed JSON: HTML shrinks about tenfold."""
    data = {
        "url": site.url,
        "key": site.key,
        "pages": [{"url": page.url, "html": page.html} for page in site.pages],
    }
    return zlib.compress(json.dumps(data, ensure_ascii=False).encode("utf-8"))


def _unpack_site(blob: bytes) -> Site:
    data = json.loads(zlib.decompress(blob).decode("utf-8"))
    pages = tuple(Page(page["url"], page["html"]) for page in data["pages"])
    return Site(url=data["url"], key=data["key"], pages=pages)


def _label(row: sqlite3.Row) -> Label:
    return Label(
        profile=row["profile"],
        key=row["key"],
        run_id=row["run_id"],
        is_lead=bool(row["is_lead"]),
        note=row["note"],
        labelled_at=datetime.fromisoformat(row["labelled_at"]),
    )


def _snapshot(row: sqlite3.Row) -> Snapshot | None:
    if row["site"] is None:
        return None
    return Snapshot(
        run_id=row["run_id"],
        profile=row["profile"],
        key=row["key"],
        candidate=Candidate.model_validate_json(row["candidate_json"]),
        site=_unpack_site(row["site"]),
        saved_at=datetime.fromisoformat(row["saved_at"]),
    )


def _fit_score(answer: str) -> int | None:
    """The fit score in a model answer that passed its checks, if it has one."""
    try:
        data = json.loads(answer)
    except ValueError:
        return None
    fit = data.get("fit_score") if isinstance(data, dict) else None
    return fit if isinstance(fit, int) and not isinstance(fit, bool) else None
