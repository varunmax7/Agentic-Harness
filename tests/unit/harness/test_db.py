import sqlite3

import pytest

from roc.harness.db import SCHEMA_VERSION, begin_immediate, connect

TABLES = {"schema_version", "runs", "incidents", "approvals", "action_log", "audit_events"}


def test_connect_creates_schema(tmp_path):
    conn = connect(tmp_path / "harness.db")
    names = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    assert names >= TABLES


def test_connect_sets_wal_mode(tmp_path):
    conn = connect(tmp_path / "harness.db")
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode == "wal"


def test_schema_version_row_written_once(tmp_path):
    path = tmp_path / "harness.db"
    connect(path)
    connect(path)  # second open must not duplicate or error
    conn = connect(path)
    rows = conn.execute("SELECT version FROM schema_version").fetchall()
    assert [tuple(row) for row in rows] == [(SCHEMA_VERSION,)]


def test_approvals_status_check_constraint(tmp_path):
    conn = connect(tmp_path / "harness.db")
    with begin_immediate(conn):
        conn.execute(
            "INSERT INTO approvals (approval_id, thread_id, incident_id, plan_id, "
            "action_hashes_json, request_json, status, requested_at) "
            "VALUES ('APR-1','thr-1','INC-1','P-1','[]','{}','pending','2026-01-01T00:00:00Z')"
        )
    with pytest.raises(sqlite3.IntegrityError), begin_immediate(conn):
        conn.execute(
            "INSERT INTO approvals (approval_id, thread_id, incident_id, plan_id, "
            "action_hashes_json, request_json, status, requested_at) "
            "VALUES ('APR-2','thr-1','INC-1','P-1','[]','{}','bogus','2026-01-01T00:00:00Z')"
        )


def test_action_log_primary_key_is_idempotency_key(tmp_path):
    conn = connect(tmp_path / "harness.db")
    with begin_immediate(conn):
        conn.execute(
            "INSERT INTO action_log (idempotency_key, approval_id, tool, args_json, status, "
            "attempts, started_at) VALUES ('idem-1','APR-1','fetch_logs','{}','started',1,'t')"
        )
    with pytest.raises(sqlite3.IntegrityError), begin_immediate(conn):
        conn.execute(
            "INSERT INTO action_log (idempotency_key, approval_id, tool, args_json, status, "
            "attempts, started_at) VALUES ('idem-1','APR-1','fetch_logs','{}','started',1,'t')"
        )


def test_begin_immediate_rolls_back_on_error(tmp_path):
    conn = connect(tmp_path / "harness.db")
    with pytest.raises(sqlite3.IntegrityError), begin_immediate(conn):
        conn.execute(
            "INSERT INTO runs (thread_id, run_id, run_config_json, status, created_at, "
            "updated_at) VALUES ('thr-1','run-1','{}','RUNNING','t','t')"
        )
        conn.execute(
            "INSERT INTO approvals (approval_id, thread_id, incident_id, plan_id, "
            "action_hashes_json, request_json, status, requested_at) "
            "VALUES ('APR-1','thr-1','INC-1','P-1','[]','{}','bogus','t')"
        )
    rows = conn.execute("SELECT * FROM runs WHERE thread_id='thr-1'").fetchall()
    assert rows == []
