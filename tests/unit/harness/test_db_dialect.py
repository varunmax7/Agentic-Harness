"""The SQLite → Postgres statement translation (ADR 0009), with no database involved.

`PgConn` keeps the harness's 115 query sites unchanged by translating the three SQLite-isms
they use. These tests pin that translation; `tests/integration/test_postgres_backend.py`
proves the result actually behaves against a real Postgres.
"""

import pytest

from roc.harness.db import (
    _DDL_PG,
    _DDL_PG_TABLES,
    _DDL_SQLITE,
    HARNESS_TABLES,
    backend_for,
    to_pg_placeholders,
    to_pg_sql,
)


def test_placeholders_become_psycopg_style() -> None:
    assert to_pg_sql("SELECT 1 WHERE a = ? AND b = ?") == "SELECT 1 WHERE a = %s AND b = %s"


def test_a_statement_without_placeholders_is_unchanged() -> None:
    sql = "SELECT hash FROM audit_events ORDER BY seq DESC LIMIT 1"
    assert to_pg_sql(sql) == sql


def test_insert_or_ignore_becomes_on_conflict_do_nothing() -> None:
    """The harness's twelve `INSERT OR IGNORE`s all mean the same thing: this row may already
    exist after a crash re-execution, leave the first one alone (I3/I4)."""
    out = to_pg_sql("INSERT OR IGNORE INTO approvals (approval_id, thread_id) VALUES (?,?)")
    assert out == (
        "INSERT INTO approvals (approval_id, thread_id) VALUES (%s,%s) ON CONFLICT DO NOTHING"
    )


def test_insert_or_ignore_survives_newlines_and_a_trailing_semicolon() -> None:
    out = to_pg_sql("INSERT OR IGNORE INTO audit_events\n  (event_id) VALUES (?);")
    assert out.endswith("ON CONFLICT DO NOTHING")
    assert "VALUES (%s)" in out
    assert ";" not in out, "the semicolon has to go, or ON CONFLICT lands after it"


def test_a_literal_percent_is_refused_rather_than_guessed() -> None:
    """`%` is psycopg's own escape. No harness statement has one today; one arriving later
    must fail loudly here instead of being misread as a placeholder at runtime."""
    with pytest.raises(ValueError, match="literal '%'"):
        to_pg_placeholders("SELECT 1 WHERE tool LIKE '%job%'")


def test_only_the_identity_column_differs_between_the_two_table_schemas() -> None:
    """The tables are the same on both backends bar one column type; if they ever diverge
    further, this is the test that says so."""
    assert "seq INTEGER PRIMARY KEY AUTOINCREMENT" in _DDL_SQLITE
    assert "seq BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY" in _DDL_PG_TABLES
    assert "AUTOINCREMENT" not in _DDL_PG_TABLES
    normalised = _DDL_PG_TABLES.replace(
        "seq BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY",
        "seq INTEGER PRIMARY KEY AUTOINCREMENT",
    )
    assert normalised == _DDL_SQLITE


def test_the_postgres_schema_locks_every_table_against_a_rest_api() -> None:
    """Postgres gets more than the tables: RLS on each one, with no policies.

    A Data API over the same database (Supabase's PostgREST) reaches tables created by raw
    DDL with the project's *public* key unless RLS says otherwise — measured on a real
    project, it could read the audit log and PATCH an approval to "approved". SQLite has no
    such exposure, which is why only the Postgres schema carries this.
    """
    for table in HARNESS_TABLES:
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;" in _DDL_PG
    assert "REVOKE ALL ON TABLE" in _DDL_PG
    # Conditional, because a plain Postgres has no `anon`/`authenticated` roles to revoke from.
    assert "FROM pg_roles WHERE rolname = role_name" in _DDL_PG
    assert _DDL_PG.startswith(_DDL_PG_TABLES), "the hardening is appended, not interleaved"


def test_backend_is_chosen_by_the_presence_of_a_dsn() -> None:
    assert backend_for(None) == "sqlite"
    assert backend_for("") == "sqlite"
    assert backend_for("postgresql://u:p@h:5432/db") == "postgres"


def test_sqlite_connection_satisfies_the_harness_protocol(tmp_path) -> None:
    """The whole reason `HarnessConn` is a Protocol: the 14 modules annotated with it keep
    taking a plain `sqlite3.Connection` with no adapter in between."""
    from roc.harness.db import HarnessConn, connect

    conn: HarnessConn = connect(tmp_path / "harness.db")
    try:
        assert conn.execute("SELECT version FROM schema_version").fetchone()["version"] == 1
    finally:
        conn.close()


def test_postgres_backend_without_a_dsn_is_an_error(tmp_path) -> None:
    from roc.harness.db import connect

    with pytest.raises(ValueError, match="needs a database_url"):
        connect(tmp_path / "harness.db", backend="postgres")
