"""harness.db: schema and connection helpers (implementation.md §9.8.2, §9.12.3).

Two backends behind one `HarnessConn` Protocol (ADR 0009):

* **SQLite** (default) — a file per `var_dir`, WAL mode, `CREATE TABLE IF NOT EXISTS`
  migrations only, no destructive ones. This is what every test, every eval run and every
  local `roc run` uses, and what I10's per-run isolation depends on.
* **Postgres** (`ROC_DATABASE_URL`) — the deployed service's shared store, Supabase or any
  other Postgres. Same tables, same queries: `PgConn` translates the three SQLite-isms the
  harness relies on (`?` placeholders, `INSERT OR IGNORE`, `BEGIN IMMEDIATE`) rather than
  forking 115 call sites, and `_DDL_PG` spells out the one type that differs.

`HarnessConn` is a Protocol, not a union, so `sqlite3.Connection` satisfies it structurally
and the harness modules keep working untouched — the same trick `AuditCtx` and `ClockProtocol`
already use in this codebase.
"""

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, Protocol

SCHEMA_VERSION = 1

#: `pg_advisory_xact_lock` key standing in for SQLite's `BEGIN IMMEDIATE` writer lock. Any
#: constant works as long as every writer agrees on it; this one is "ROC" in hex.
AUDIT_WRITER_LOCK_KEY = 0x524F43

Backend = Literal["sqlite", "postgres"]


class HarnessCursor(Protocol):
    """The cursor surface the harness uses. `sqlite3.Cursor` and `psycopg.Cursor` both match.

    Iterable as well as fetchable: `audit.export` streams the whole table with `yield from`
    rather than materialising it.
    """

    def fetchone(self) -> Any: ...
    def fetchall(self) -> Any: ...
    def __iter__(self) -> Iterator[Any]: ...


class HarnessConn(Protocol):
    """The connection surface the harness uses, satisfied by `sqlite3.Connection` as-is.

    Rows must be addressable by column name (`row["event_id"]`) and convertible with
    `dict(row)` — `sqlite3.Row` and psycopg's `dict_row` both are. Nothing in `roc.harness`
    addresses a harness-db row positionally (`row[0]`); `roc.mockenv`'s world does, but the
    world is always SQLite (ADR 0009).
    """

    def execute(self, sql: str, parameters: Sequence[Any] = ..., /) -> HarnessCursor: ...
    def commit(self) -> None: ...
    def close(self) -> None: ...


_DDL_SQLITE = """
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

#: The same schema for Postgres. Spelled out rather than regex-translated: `seq` is the only
#: column whose type differs (`INTEGER … AUTOINCREMENT` is SQLite's rowid alias; Postgres
#: wants an identity column), and a schema is worth reading literally.
_DDL_PG_TABLES = _DDL_SQLITE.replace(
    "seq INTEGER PRIMARY KEY AUTOINCREMENT",
    "seq BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY",
)

HARNESS_TABLES = ("runs", "incidents", "approvals", "action_log", "audit_events", "schema_version")

#: Shut these tables out of any REST/Data API layered over the same database.
#:
#: Measured on a real Supabase project before this existed: the project's *publishable* key —
#: which is public by design and ships inside the console's JavaScript bundle — could read
#: every audit row and `PATCH` an approval to "approved". That forges a human decision (I2)
#: and rewrites the supposedly tamper-evident chain, which would make the central claim of
#: this system false in the one deployment anyone can see. Tables created through Supabase's
#: dashboard get RLS enabled for them; tables created by raw DDL, like these, do not.
#:
#: Enabling RLS with **no policies** denies everything to the `anon`/`authenticated` roles
#: PostgREST uses, while the harness itself is unaffected: it connects as the role that owns
#: these tables, and Postgres exempts a table's owner from RLS unless
#: `FORCE ROW LEVEL SECURITY` is set. The `REVOKE` is defence in depth for the same roles, and
#: is conditional because a plain Postgres (the local container, CI) has no such roles.
_DDL_PG_HARDENING = (
    "".join(f"\nALTER TABLE {table} ENABLE ROW LEVEL SECURITY;" for table in HARNESS_TABLES)
    + f"""
DO $$
DECLARE role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('REVOKE ALL ON TABLE {", ".join(HARNESS_TABLES)} FROM %I', role_name);
        END IF;
    END LOOP;
END $$;
"""
)

_DDL_PG = _DDL_PG_TABLES + _DDL_PG_HARDENING


def to_pg_placeholders(sql: str) -> str:
    """Rewrite SQLite's `?` placeholders as psycopg's `%s`.

    No harness statement contains a `%` today (checked across `src/roc`), and `%` is psycopg's
    own escape character — a `LIKE '%x%'` arriving here later would be misread as a
    placeholder and fail at a confusing distance from its cause. So this refuses outright
    rather than guessing where doubling belongs: whoever adds that statement doubles the `%`
    themselves, or gives `PgConn` a real parser.
    """
    if "%" in sql:
        raise ValueError(
            "harness SQL with a literal '%' needs explicit escaping for psycopg; "
            f"got: {sql.strip()[:80]!r}"
        )
    return sql.replace("?", "%s")


def to_pg_sql(sql: str) -> str:
    """Translate one harness statement from SQLite to Postgres.

    Only three constructs need it, and all three are checked by
    `tests/unit/harness/test_db_dialect.py`:

    * `?` → `%s` (above);
    * `INSERT OR IGNORE INTO …` → `INSERT INTO … ON CONFLICT DO NOTHING`, which is what every
      one of the harness's twelve uses means — "this row may already exist after a crash
      re-execution, leave the first one alone" (I3/I4);
    * `BEGIN IMMEDIATE` → `BEGIN` plus an advisory lock, handled in `begin_immediate` because
      it needs two statements.
    """
    out = to_pg_placeholders(sql)
    stripped = out.lstrip()
    if stripped[:21].upper().startswith("INSERT OR IGNORE INTO"):
        head, _, tail = stripped.partition("INSERT OR IGNORE INTO")
        out = f"{head}INSERT INTO{tail.rstrip().rstrip(';')} ON CONFLICT DO NOTHING"
    return out


class PgCursor:
    """Wraps a psycopg cursor so `fetchone`/`fetchall` behave like `sqlite3`'s.

    psycopg keeps the result on the cursor, so a chained `conn.execute(...).fetchone()` works
    the same way; the only difference worth smoothing is that a non-SELECT has no result set
    and psycopg raises instead of returning `None`.
    """

    def __init__(self, cursor: Any) -> None:
        self._cursor = cursor

    def fetchone(self) -> Any:
        if self._cursor.description is None:
            return None
        return self._cursor.fetchone()

    def fetchall(self) -> Any:
        if self._cursor.description is None:
            return []
        return self._cursor.fetchall()

    def __iter__(self) -> Iterator[Any]:
        if self._cursor.description is None:
            return iter(())
        return iter(self._cursor)


class PgConn:
    """A `HarnessConn` over psycopg, translating SQLite's dialect as it goes.

    Runs with `autocommit=True` so it mirrors the SQLite connection's `isolation_level=None`:
    statements outside `begin_immediate` land immediately, and `begin_immediate` opens the
    transaction explicitly. That keeps the audit chain's read-last-hash-then-insert sequence
    atomic in exactly the same shape on both backends.
    """

    def __init__(self, dsn: str) -> None:
        import psycopg
        from psycopg.rows import dict_row

        self._conn = psycopg.connect(
            dsn,
            autocommit=True,
            row_factory=dict_row,
            # Supabase is reached through pgbouncer. In transaction mode it hands a different
            # server connection to each transaction, so a prepared statement cached on one
            # is gone on the next ("prepared statement ... does not exist"). psycopg starts
            # preparing a statement automatically after it has seen it five times, which is
            # exactly often enough for the harness's hot queries to hit this in production
            # and never in a short test. Disabled rather than relying on the connection
            # string naming a session-mode port.
            prepare_threshold=None,
        )

    def execute(self, sql: str, parameters: Sequence[Any] = (), /) -> HarnessCursor:
        if sql.lstrip()[:6].upper() == "PRAGMA":
            return PgCursor(_NoResult())  # SQLite tuning knobs have no Postgres equivalent
        cursor = self._conn.execute(to_pg_sql(sql), tuple(parameters) or None)
        return PgCursor(cursor)

    def executescript(self, script: str) -> None:
        self._conn.execute(script)  # psycopg sends a multi-statement script in one round trip

    def commit(self) -> None:
        if not self._conn.autocommit:  # pragma: no cover - autocommit is set in __init__
            self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    @property
    def raw(self) -> Any:
        """The underlying psycopg connection, for code that needs real Postgres features."""
        return self._conn


class _NoResult:
    description = None

    def fetchone(self) -> Any:  # pragma: no cover - never reached; description is None
        return None

    def fetchall(self) -> Any:  # pragma: no cover - never reached; description is None
        return []

    def __iter__(self) -> Iterator[Any]:  # pragma: no cover - same
        return iter(())


def backend_for(database_url: str | None) -> Backend:
    return "postgres" if database_url else "sqlite"


def connect(
    path: Path, *, database_url: str | None = None, backend: Backend | None = None
) -> HarnessConn:
    """Open harness storage with the current schema applied.

    `path` is the SQLite file. Pass `database_url` (or set `ROC_DATABASE_URL`, which the
    callers that own a `RocSettings` do) to use Postgres instead, in which case `path` is
    ignored. Pass `backend="sqlite"` to pin SQLite regardless — `roc eval` does, because I10
    gives every eval run its own isolated database and a shared Postgres would break that.
    """
    if backend is None:
        backend = backend_for(database_url)
    if backend == "postgres":
        if not database_url:
            raise ValueError("backend='postgres' needs a database_url")
        conn = PgConn(database_url)
        migrate(conn, backend="postgres")
        return conn

    path.parent.mkdir(parents=True, exist_ok=True)
    sqlite_conn = sqlite3.connect(str(path), isolation_level=None)
    sqlite_conn.row_factory = sqlite3.Row
    sqlite_conn.execute("PRAGMA journal_mode=WAL")
    sqlite_conn.execute("PRAGMA foreign_keys=ON")
    migrate(sqlite_conn)
    return sqlite_conn


def open_harness_db(var_dir: Path, *, backend: Backend | None = None) -> HarnessConn:
    """Open the harness store the way the *application* should: Postgres when
    `ROC_DATABASE_URL` is set, else `<var_dir>/harness.db`.

    `connect` deliberately does not read settings, so a developer with `ROC_DATABASE_URL`
    exported cannot accidentally point the test suite at a real database — tests call
    `connect` directly and stay on SQLite. Pass `backend="sqlite"` to pin the file backend:
    `roc eval` does, because I10 gives every eval run its own isolated database.
    """
    from roc.settings import get_settings

    return connect(
        var_dir / "harness.db",
        database_url=get_settings().database_url,
        backend=backend,
    )


def migrate(conn: Any, *, backend: Backend = "sqlite") -> None:
    conn.executescript(_DDL_PG if backend == "postgres" else _DDL_SQLITE)
    row = conn.execute("SELECT version FROM schema_version").fetchone()
    if row is None:
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))


@contextmanager
def begin_immediate(conn: Any) -> Iterator[Any]:
    """Wrap a write transaction so concurrent writers serialise, on either backend.

    SQLite takes its write lock up front with `BEGIN IMMEDIATE`. Postgres has no equivalent
    statement — `BEGIN` alone would let two transactions both read the audit chain's last
    hash and then both insert, forking the chain — so it takes a transaction-scoped advisory
    lock instead, released automatically on commit or rollback. Both give the audit log's
    read-then-insert the single-writer guarantee §9.12.3 depends on.
    """
    is_pg = isinstance(conn, PgConn)
    conn.execute("BEGIN") if is_pg else conn.execute("BEGIN IMMEDIATE")
    if is_pg:
        conn.execute("SELECT pg_advisory_xact_lock(?)", (AUDIT_WRITER_LOCK_KEY,))
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
