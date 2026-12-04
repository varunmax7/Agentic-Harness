"""harness.db: schema and connection helpers (implementation.md §9.8.2, §9.12.3).

WAL mode, `schema_version` table, and `CREATE TABLE IF NOT EXISTS` migrations only —
no destructive migrations.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 1

_DDL = """
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);

CREATE TABLE IF NOT EXISTS runs (
    thread_id TEXT PRIMARY KEY,
    run_id TEXT UNIQUE,
    run_config_json TEXT,
    status TEXT,
    created_at TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS incidents (
    incident_id TEXT PRIMARY KEY,
    thread_id TEXT,
    scenario_id TEXT,
    status TEXT,
    root_cause TEXT,
    runbook_id TEXT,
    outcome TEXT,
    report_path TEXT,
    opened_at TEXT,
    closed_at TEXT
);

CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY,
    thread_id TEXT,
    incident_id TEXT,
    plan_id TEXT,
    action_hashes_json TEXT,
    request_json TEXT,
    status TEXT CHECK (status IN ('pending', 'approved', 'rejected')),
    requested_at TEXT,
    decided_at TEXT,
    approver TEXT,
    comment TEXT
);

CREATE TABLE IF NOT EXISTS action_log (
    idempotency_key TEXT PRIMARY KEY,
    approval_id TEXT,
    tool TEXT,
    args_json TEXT,
    status TEXT CHECK (status IN ('started', 'succeeded', 'failed')),
    result_json TEXT,
    attempts INT,
    started_at TEXT,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS audit_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT UNIQUE NOT NULL,
    ts_utc TEXT NOT NULL,
    ts_ist TEXT NOT NULL,
    sim_ts TEXT,
    run_id TEXT,
    thread_id TEXT,
    incident_id TEXT,
    actor TEXT NOT NULL,
    event_type TEXT NOT NULL,
    traceable INT NOT NULL,
    payload_json TEXT NOT NULL,
    trace_id TEXT,
    span_id TEXT,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
"""


def connect(path: Path) -> sqlite3.Connection:
    """Open (creating if needed) harness.db with WAL mode and the current schema applied."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    conn.executescript(_DDL)
    row = conn.execute("SELECT version FROM schema_version").fetchone()
    if row is None:
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))


@contextmanager
def begin_immediate(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Wrap a write transaction in BEGIN IMMEDIATE, committing on success, rolling back on error."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
