"""The SQLite schema, as numbered migrations. PRAGMA user_version counts the ones that ran, and
store.py runs the rest in order. A migration that shipped is never edited; a change is a new one
at the end.
"""

from __future__ import annotations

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
    # 0.5.0: the pages each firm was judged on, and a person's labels, so the decisions can be
    # scored against the labels and a new model or prompt tried on the same pages.
    """
    CREATE TABLE snapshots (
        run_id TEXT NOT NULL,
        profile TEXT NOT NULL,
        key TEXT NOT NULL,
        saved_at TEXT NOT NULL,
        candidate_json TEXT NOT NULL,
        site BLOB NOT NULL,
        PRIMARY KEY (run_id, profile, key)
    );
    CREATE TABLE labels (
        profile TEXT NOT NULL,
        key TEXT NOT NULL,
        run_id TEXT NOT NULL,
        is_lead INTEGER NOT NULL CHECK (is_lead IN (0, 1)),
        note TEXT NOT NULL DEFAULT '',
        labelled_at TEXT NOT NULL,
        PRIMARY KEY (profile, key)
    );
    """,
    # 0.6.0: learning from mistakes. A stronger model's decisions on the saved pages, what
    # happened to the leads in Airtable, and the lesson sets drawn from both, with the test
    # that decided whether each set was used.
    """
    CREATE TABLE reviews (
        run_id TEXT NOT NULL,
        profile TEXT NOT NULL,
        key TEXT NOT NULL,
        model TEXT NOT NULL,
        reviewed_at TEXT NOT NULL,
        cost_usd REAL,
        result_json TEXT NOT NULL,
        PRIMARY KEY (run_id, profile, key)
    );
    CREATE TABLE outcomes (
        profile TEXT NOT NULL,
        key TEXT NOT NULL,
        stage TEXT NOT NULL,
        seen_at TEXT NOT NULL,
        PRIMARY KEY (profile, key)
    );
    CREATE TABLE lesson_sets (
        id INTEGER PRIMARY KEY,
        profile TEXT NOT NULL,
        run_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        status TEXT NOT NULL
            CHECK (status IN ('active', 'replaced', 'not kept', 'pending', 'off')),
        lessons_json TEXT NOT NULL,
        test_json TEXT
    );
    CREATE INDEX lesson_sets_by_profile ON lesson_sets (profile, status);
    """,
    # 0.6.1: a set that waited for a test is replaced by any later set of its profile; 0.6.0
    # left such sets waiting.
    """
    UPDATE lesson_sets SET status = 'replaced'
    WHERE status = 'pending'
      AND EXISTS (
        SELECT 1 FROM lesson_sets AS later
        WHERE later.profile = lesson_sets.profile AND later.id > lesson_sets.id
      );
    """,
)
