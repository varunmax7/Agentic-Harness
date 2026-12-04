"""The mock ops world: ``world.db`` schema, physics and write effects (§9.3.2, §9.3.5).

One world per run, stored at ``var/runs/<run_id>/world.db``. Every mutation that models a
real side effect runs inside ``BEGIN IMMEDIATE`` so idempotency dedupe (I3) is atomic.
"""

import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from roc.domain.ids import canonical_json
from roc.mockenv.clock import IST, SimClock, format_iso, parse_iso
from roc.mockenv.conditions import evaluate_condition
from roc.mockenv.logs import LogSignal, generate_log_lines

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS world_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sim_clock (id INTEGER PRIMARY KEY CHECK (id = 1), now TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY, host TEXT, status TEXT, exit_code INT, error TEXT,
    last_run_id TEXT, params_json TEXT, blockers_json TEXT, duration_s INT, on_success_json TEXT
);
CREATE TABLE IF NOT EXISTS job_runs (
    run_id TEXT PRIMARY KEY, job_id TEXT,
    trigger TEXT CHECK (trigger IN ('scheduler','agent')),
    started_at TEXT, ended_at TEXT, status TEXT, exit_code INT, params_json TEXT
);
CREATE TABLE IF NOT EXISTS log_lines (
    job_id TEXT, run_id TEXT, seq INT, ts TEXT, level TEXT, logger TEXT, msg TEXT,
    PRIMARY KEY (job_id, run_id, seq)
);
CREATE TABLE IF NOT EXISTS files (
    source TEXT, file_type TEXT, business_date TEXT, expected_by TEXT, arrives_at TEXT,
    size_bytes INT, expected_size INT, checksum_ok INT, retransmit_delay_s INT,
    PRIMARY KEY (source, file_type, business_date)
);
CREATE TABLE IF NOT EXISTS metrics (target TEXT, metric TEXT, ts TEXT, value REAL);
CREATE TABLE IF NOT EXISTS services (
    service TEXT PRIMARY KEY, status TEXT, pool_in_use INT, pool_max INT
);
CREATE TABLE IF NOT EXISTS db_sessions (
    db TEXT, pid INT, user TEXT, state TEXT, duration_s INT, blocking INT, waiting_on INT,
    query TEXT, PRIMARY KEY (db, pid)
);
CREATE TABLE IF NOT EXISTS queues (
    queue TEXT PRIMARY KEY, lag INT, head_message_id TEXT, head_failures INT, dlq_depth INT
);
CREATE TABLE IF NOT EXISTS certificates (
    endpoint TEXT PRIMARY KEY, subject TEXT, not_after TEXT
);
CREATE TABLE IF NOT EXISTS reference_data (dataset TEXT PRIMARY KEY, as_of TEXT, rows INT);
CREATE TABLE IF NOT EXISTS changes (
    change_id TEXT PRIMARY KEY, ts TEXT, service TEXT, summary TEXT, author TEXT,
    rolled_back INT DEFAULT 0, inverse_json TEXT
);
CREATE TABLE IF NOT EXISTS reconciliation (
    business_date TEXT PRIMARY KEY, unsettled_count INT, breaks INT
);
CREATE TABLE IF NOT EXISTS side_effects (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, idempotency_key TEXT UNIQUE NOT NULL,
    tool TEXT, args_json TEXT, applied_at TEXT, result_json TEXT
);
CREATE TABLE IF NOT EXISTS fault_counters (target TEXT PRIMARY KEY, n INT NOT NULL);
CREATE TABLE IF NOT EXISTS tool_calls (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, tool TEXT, args_json TEXT, at TEXT, outcome TEXT
);
"""

# §9.3.1 — fixed pipeline topology and default hosts.
JOB_GRAPH: dict[str, list[str]] = {
    "trade_capture_eod": [],
    "exchange_file_ingest_nse": [],
    "exchange_file_ingest_bse": [],
    "exchange_file_ingest_mcx": [],
    "trade_enrichment": [
        "trade_capture_eod",
        "exchange_file_ingest_nse",
        "exchange_file_ingest_bse",
        "exchange_file_ingest_mcx",
    ],
    "settlement_batch": ["trade_enrichment"],
    "clearing_recon": ["settlement_batch"],
    "regulatory_report_gen": ["clearing_recon"],
    "regulatory_report_submit": ["regulatory_report_gen"],
}
DEFAULT_HOST = {
    "trade_capture_eod": "batch-01",
    "exchange_file_ingest_nse": "batch-01",
    "exchange_file_ingest_bse": "batch-01",
    "exchange_file_ingest_mcx": "batch-01",
    "trade_enrichment": "batch-01",
    "settlement_batch": "batch-01",
    "clearing_recon": "batch-02",
    "regulatory_report_gen": "batch-02",
    "regulatory_report_submit": "batch-02",
}
CERT_ENDPOINTS = ["sftp.nse-sim", "sftp.bse-sim", "sftp.mcx-sim", "upload.regportal-sim"]
REFERENCE_DATASETS = ["fx_rates", "security_master"]


def _downstream_of(job_id: str) -> list[str]:
    return [j for j, ups in JOB_GRAPH.items() if job_id in ups]


# ------------------------------------------------------------------ scenario-facing init models


class JobInit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["SUCCESS", "FAILED", "RUNNING", "NOT_RUN"] = "SUCCESS"
    exit_code: int | None = None
    host: str | None = None
    duration_s: int = 120
    error: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    blockers: list[dict[str, Any]] = Field(default_factory=list)
    on_success: list[dict[str, Any]] = Field(default_factory=list)


class FileInit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str
    file_type: Literal["obligation", "trades"]
    business_date: date
    expected_by: str  # "HH:MM", IST, on business_date + 1 (overnight window)
    arrives_at: str | None = None  # "HH:MM" or None (never arrives)
    size_bytes: int = 0
    expected_size: int = 0
    checksum_ok: bool = True
    retransmit_delay_s: int = 360


class LogSignalInit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pos: float = Field(ge=0, le=1)
    level: str
    logger: str
    msg: str


class LogsInit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    noise_lines: int = 380
    seed: int = 1
    signals: list[LogSignalInit] = Field(default_factory=list)
    red_herrings: list[LogSignalInit] = Field(default_factory=list)


class ServiceInit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["healthy", "wedged"] = "healthy"
    pool_in_use: int = 10
    pool_max: int = 50


class DbSessionInit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    db: str
    pid: int
    user: str
    state: str = "idle"
    duration_s: int = 60
    blocking: bool = False
    waiting_on: int | None = None
    query: str = ""


class QueueInit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lag: int = 0
    head_message_id: str = "m-1"
    head_failures: int = 0
    dlq_depth: int = 0


class CertificateInit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str
    not_after: str  # ISO datetime


class ReferenceDataInit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    as_of: date
    rows: int = 1000


class ChangeInit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    change_id: str
    ts: str  # ISO datetime
    service: str
    summary: str
    author: str
    rolled_back: bool = False
    inverse: dict[str, Any] = Field(default_factory=dict)


class ReconciliationInit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unsettled_count: int = 0
    breaks: int = 0


class WorldInit(BaseModel):
    """The ``world:`` block of a scenario file."""

    model_config = ConfigDict(extra="forbid")
    sim_start: datetime
    jobs: dict[str, JobInit] = Field(default_factory=dict)
    files: list[FileInit] = Field(default_factory=list)
    metrics: dict[str, dict[str, float]] = Field(default_factory=dict)
    logs: dict[str, LogsInit] = Field(default_factory=dict)
    services: dict[str, ServiceInit] = Field(default_factory=dict)
    db_sessions: list[DbSessionInit] = Field(default_factory=list)
    queues: dict[str, QueueInit] = Field(default_factory=dict)
    certificates: dict[str, CertificateInit] = Field(default_factory=dict)
    reference_data: dict[str, ReferenceDataInit] = Field(default_factory=dict)
    changes: list[ChangeInit] = Field(default_factory=list)
    reconciliation: dict[str, ReconciliationInit] = Field(default_factory=dict)


# --------------------------------------------------------------------------- timing (§9.3.6)

TOOL_LATENCY_S: dict[str, float] = {
    "read": 0.3,
    "fetch_logs": 1.2,
    "write": 2.0,
    "notify": 0.2,
}
TOOL_TIMEOUT_S: dict[str, float] = {"read": 10.0, "write": 30.0}


class WriteResult(BaseModel):
    """What :meth:`World.apply_write` hands back, before the tool adds its own fields."""

    model_config = ConfigDict(extra="allow")
    replayed: bool


class World:
    """A single run's simulated ops environment, backed by ``world.db``."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.clock = SimClock(conn)

    # -- lifecycle --------------------------------------------------------

    @classmethod
    def create(cls, run_dir: Path, scenario: "Any", *, business_date: date) -> "World":
        """Build a fresh ``world.db`` under ``run_dir`` from a loaded ``ScenarioSpec``."""
        run_dir.mkdir(parents=True, exist_ok=True)
        db_path = run_dir / "world.db"
        if db_path.exists():
            db_path.unlink()
        conn = sqlite3.connect(db_path, isolation_level=None)
        conn.executescript(SCHEMA_SQL)
        world = cls(conn)
        world._seed(scenario.world, business_date=business_date, scenario_id=scenario.id)
        return world

    @classmethod
    def open(cls, run_dir: Path) -> "World":
        conn = sqlite3.connect(run_dir / "world.db", isolation_level=None)
        return cls(conn)

    def close(self) -> None:
        self.conn.close()

    def parse_ts(self, value: str) -> datetime:
        return parse_iso(value)

    # -- seeding ------------------------------------------------------------

    def _seed(self, w: WorldInit, *, business_date: date, scenario_id: str) -> None:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            SimClock.init(self.conn, w.sim_start)
            self.conn.execute(
                "INSERT INTO world_meta (key, value) VALUES ('business_date', ?), "
                "('scenario_id', ?)",
                (business_date.isoformat(), scenario_id),
            )

            for host in ("batch-01", "batch-02"):
                self.conn.execute(
                    "INSERT INTO metrics (target, metric, ts, value) "
                    "VALUES (?, 'disk_used_pct', ?, 65), (?, 'mem_used_pct', ?, 55)",
                    (host, format_iso(w.sim_start), host, format_iso(w.sim_start)),
                )
            for host, metrics in w.metrics.items():
                for metric, value in metrics.items():
                    self.conn.execute(
                        "INSERT INTO metrics (target, metric, ts, value) VALUES (?, ?, ?, ?)",
                        (host, metric, format_iso(w.sim_start), value),
                    )

            self.conn.execute(
                "INSERT INTO services (service, status, pool_in_use, pool_max) "
                "VALUES ('settle-conn-pool', 'healthy', 10, 50)"
            )
            for service, svc in w.services.items():
                self.conn.execute(
                    "INSERT INTO services (service, status, pool_in_use, pool_max) "
                    "VALUES (?, ?, ?, ?) ON CONFLICT(service) DO UPDATE SET "
                    "status=excluded.status, pool_in_use=excluded.pool_in_use, "
                    "pool_max=excluded.pool_max",
                    (service, svc.status, svc.pool_in_use, svc.pool_max),
                )

            for s in w.db_sessions:
                self.conn.execute(
                    "INSERT INTO db_sessions "
                    "(db, pid, user, state, duration_s, blocking, waiting_on, query) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        s.db,
                        s.pid,
                        s.user,
                        s.state,
                        s.duration_s,
                        int(s.blocking),
                        s.waiting_on,
                        s.query,
                    ),
                )

            self.conn.execute(
                "INSERT INTO queues (queue, lag, head_message_id, head_failures, dlq_depth) "
                "VALUES ('trade-events', 120, 'm-1', 0, 0)"
            )
            for queue, q in w.queues.items():
                self.conn.execute(
                    "INSERT INTO queues (queue, lag, head_message_id, head_failures, dlq_depth) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT(queue) DO UPDATE SET "
                    "lag=excluded.lag, head_message_id=excluded.head_message_id, "
                    "head_failures=excluded.head_failures, dlq_depth=excluded.dlq_depth",
                    (queue, q.lag, q.head_message_id, q.head_failures, q.dlq_depth),
                )

            far_future = format_iso(w.sim_start + timedelta(days=365))
            for endpoint in CERT_ENDPOINTS:
                self.conn.execute(
                    "INSERT INTO certificates (endpoint, subject, not_after) VALUES (?, ?, ?)",
                    (endpoint, f"CN={endpoint}", far_future),
                )
            for endpoint, cert in w.certificates.items():
                self.conn.execute(
                    "UPDATE certificates SET subject = ?, not_after = ? WHERE endpoint = ?",
                    (cert.subject, cert.not_after, endpoint),
                )

            for dataset in REFERENCE_DATASETS:
                self.conn.execute(
                    "INSERT INTO reference_data (dataset, as_of, rows) VALUES (?, ?, 50000)",
                    (dataset, business_date.isoformat()),
                )
            for dataset, ref in w.reference_data.items():
                self.conn.execute(
                    "UPDATE reference_data SET as_of = ?, rows = ? WHERE dataset = ?",
                    (ref.as_of.isoformat(), ref.rows, dataset),
                )

            for c in w.changes:
                self.conn.execute(
                    "INSERT INTO changes "
                    "(change_id, ts, service, summary, author, rolled_back, inverse_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        c.change_id,
                        c.ts,
                        c.service,
                        c.summary,
                        c.author,
                        int(c.rolled_back),
                        canonical_json(c.inverse),
                    ),
                )

            for f in w.files:
                expected_by = self._combine_business_time(f.business_date, f.expected_by)
                arrives_at = (
                    self._combine_business_time(f.business_date, f.arrives_at)
                    if f.arrives_at
                    else None
                )
                self.conn.execute(
                    "INSERT INTO files (source, file_type, business_date, expected_by, arrives_at, "
                    "size_bytes, expected_size, checksum_ok, retransmit_delay_s) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        f.source,
                        f.file_type,
                        f.business_date.isoformat(),
                        format_iso(expected_by),
                        format_iso(arrives_at) if arrives_at else None,
                        f.size_bytes,
                        f.expected_size,
                        int(f.checksum_ok),
                        f.retransmit_delay_s,
                    ),
                )

            bd = business_date.isoformat()
            self.conn.execute(
                "INSERT INTO reconciliation (business_date, unsettled_count, breaks) "
                "VALUES (?, 0, 0)",
                (bd,),
            )
            for date_str, recon in w.reconciliation.items():
                self.conn.execute(
                    "UPDATE reconciliation SET unsettled_count = ?, breaks = ? "
                    "WHERE business_date = ?",
                    (recon.unsettled_count, recon.breaks, date_str),
                )

            for job_id, host in DEFAULT_HOST.items():
                init = w.jobs.get(job_id, JobInit())
                host_val = init.host or host
                run_id = f"{job_id}-r0"
                started = w.sim_start - timedelta(seconds=init.duration_s)
                self.conn.execute(
                    "INSERT INTO jobs (job_id, host, status, exit_code, error, last_run_id, "
                    "params_json, blockers_json, duration_s, on_success_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        job_id,
                        host_val,
                        init.status,
                        init.exit_code,
                        init.error,
                        run_id if init.status != "NOT_RUN" else None,
                        canonical_json(init.params),
                        canonical_json(init.blockers),
                        init.duration_s,
                        canonical_json(init.on_success),
                    ),
                )
                if init.status != "NOT_RUN":
                    self.conn.execute(
                        "INSERT INTO job_runs (run_id, job_id, trigger, started_at, ended_at, "
                        "status, exit_code, params_json) VALUES (?, ?, 'scheduler', ?, ?, ?, ?, ?)",
                        (
                            run_id,
                            job_id,
                            format_iso(started),
                            format_iso(w.sim_start),
                            init.status,
                            init.exit_code,
                            canonical_json(init.params),
                        ),
                    )
                    logs_init = w.logs.get(job_id)
                    if init.status == "FAILED" and logs_init is not None:
                        lines = generate_log_lines(
                            job_id=job_id,
                            run_id=run_id,
                            seed=logs_init.seed,
                            start=started,
                            noise_lines=logs_init.noise_lines,
                            signals=[LogSignal(**s.model_dump()) for s in logs_init.signals],
                            red_herrings=[
                                LogSignal(**s.model_dump()) for s in logs_init.red_herrings
                            ],
                        )
                        for line in lines:
                            self.conn.execute(
                                "INSERT INTO log_lines "
                                "(job_id, run_id, seq, ts, level, logger, msg) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                                (
                                    job_id,
                                    run_id,
                                    line.seq,
                                    format_iso(line.ts),
                                    line.level,
                                    line.logger,
                                    line.msg,
                                ),
                            )
            self.conn.execute("COMMIT")
        except Exception:
            self.conn.execute("ROLLBACK")
            raise

    @staticmethod
    def _combine_business_time(business_date: date, hhmm: str) -> datetime:
        """``expected_by``/``arrives_at`` land in the overnight window (§9.3.1): a time before
        06:00 is the next calendar day after ``business_date``."""
        h, m = (int(p) for p in hhmm.split(":"))
        day = business_date + timedelta(days=1 if h < 6 else 0)
        return datetime.combine(day, time(h, m), tzinfo=IST)

    # -- reads ---------------------------------------------------------------

    def business_date(self) -> str:
        row = self.conn.execute(
            "SELECT value FROM world_meta WHERE key = 'business_date'"
        ).fetchone()
        return str(row[0])

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def get_dependency_status(
        self, job_id: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        upstream = [
            {"job_id": j, "status": (self.get_job(j) or {}).get("status", "NOT_RUN")}
            for j in JOB_GRAPH.get(job_id, [])
        ]
        downstream = [
            {"job_id": j, "status": (self.get_job(j) or {}).get("status", "NOT_RUN")}
            for j in _downstream_of(job_id)
        ]
        return upstream, downstream

    def fetch_logs(
        self, job_id: str, run_id: str | None, max_lines: int
    ) -> tuple[list[dict[str, Any]], int]:
        if run_id is None:
            row = self.conn.execute(
                "SELECT last_run_id FROM jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            run_id = row["last_run_id"] if row else None
        if run_id is None:
            return [], 0
        rows = self.conn.execute(
            "SELECT seq, ts, level, logger, msg FROM log_lines WHERE job_id = ? AND run_id = ? "
            "ORDER BY seq LIMIT ?",
            (job_id, run_id, max_lines),
        ).fetchall()
        total = self.conn.execute(
            "SELECT COUNT(*) FROM log_lines WHERE job_id = ? AND run_id = ?", (job_id, run_id)
        ).fetchone()[0]
        return [dict(r) for r in rows], total

    def get_recent_changes(self, hours: int) -> list[dict[str, Any]]:
        cutoff = self.clock.now() - timedelta(hours=hours)
        rows = self.conn.execute(
            "SELECT * FROM changes WHERE ts >= ? ORDER BY ts DESC", (format_iso(cutoff),)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_file(self, source: str, file_type: str, business_date: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM files WHERE source = ? AND file_type = ? AND business_date = ?",
            (source, file_type, str(business_date)),
        ).fetchone()
        return dict(row) if row else None

    def get_latest_metric(self, target: str, metric: str) -> float | None:
        # ties on ``ts`` (e.g. a scenario override seeded at sim_start) break by insertion
        # order (rowid) so the most recently written value wins, not the first one seeded.
        row = self.conn.execute(
            "SELECT value FROM metrics WHERE target = ? AND metric = ? "
            "ORDER BY ts DESC, rowid DESC LIMIT 1",
            (target, metric),
        ).fetchone()
        return float(row[0]) if row else None

    def metric_series(self, target: str, metric: str, window_min: int) -> list[dict[str, Any]]:
        since = format_iso(self.clock.now() - timedelta(minutes=window_min))
        rows = self.conn.execute(
            "SELECT ts, value FROM metrics WHERE target = ? AND metric = ? AND ts >= ? "
            "ORDER BY ts, rowid",
            (target, metric, since),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_service(self, service: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM services WHERE service = ?", (service,)).fetchone()
        return dict(row) if row else None

    def list_db_sessions(self, db: str) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM db_sessions WHERE db = ?", (db,)).fetchall()
        return [dict(r) for r in rows]

    def get_queue(self, queue: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM queues WHERE queue = ?", (queue,)).fetchone()
        return dict(row) if row else None

    def get_certificate(self, endpoint: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM certificates WHERE endpoint = ?", (endpoint,)
        ).fetchone()
        return dict(row) if row else None

    def get_reference_data(self, dataset: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM reference_data WHERE dataset = ?", (dataset,)
        ).fetchone()
        return dict(row) if row else None

    def get_change(self, change_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM changes WHERE change_id = ?", (change_id,)
        ).fetchone()
        return dict(row) if row else None

    def get_reconciliation(self, business_date: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM reconciliation WHERE business_date = ?", (str(business_date),)
        ).fetchone()
        return dict(row) if row else None

    # -- condition DSL --------------------------------------------------------

    def evaluate(self, cond: dict[str, Any], *, params: dict[str, Any] | None = None) -> bool:
        return evaluate_condition(self, cond, params=params)

    # -- fault counters (§9.6.2) ----------------------------------------------

    def next_fault_call_index(self, target: str) -> int:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self.conn.execute(
                "INSERT INTO fault_counters (target, n) VALUES (?, 0) "
                "ON CONFLICT(target) DO UPDATE SET n = n + 1 RETURNING n",
                (target,),
            ).fetchone()
            index = int(row[0])
            self.conn.execute("COMMIT")
            return index
        except Exception:
            self.conn.execute("ROLLBACK")
            raise

    # -- tool-call bookkeeping -------------------------------------------------

    def record_tool_call(self, tool: str, args: dict[str, Any], outcome: str) -> None:
        self.conn.execute(
            "INSERT INTO tool_calls (tool, args_json, at, outcome) VALUES (?, ?, ?, ?)",
            (tool, canonical_json(args), format_iso(self.clock.now()), outcome),
        )
        self.conn.commit()

    def tick(self, kind: Literal["read", "fetch_logs", "write", "notify"]) -> None:
        self.clock.advance(TOOL_LATENCY_S[kind])

    def timeout_tick(self, kind: Literal["read", "write"]) -> None:
        self.clock.advance(TOOL_TIMEOUT_S[kind])

    @contextmanager
    def atomic(self) -> "Any":
        """``BEGIN IMMEDIATE`` unless already inside one — lets ``run_job`` nest inside
        ``apply_write``'s transaction instead of erroring on a double BEGIN."""
        already_open = self.conn.in_transaction
        if not already_open:
            self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except Exception:
            if not already_open:
                self.conn.execute("ROLLBACK")
            raise
        else:
            if not already_open:
                self.conn.execute("COMMIT")

    # -- idempotent writes (I2, I3) --------------------------------------------

    def apply_write(
        self, idempotency_key: str, tool: str, args: dict[str, Any], effect: "Any"
    ) -> tuple[dict[str, Any], bool]:
        """Apply ``effect()`` exactly once per ``idempotency_key``; replay the stored result
        on every later call with the same key (§9.3.5)."""
        with self.atomic():
            row = self.conn.execute(
                "SELECT result_json FROM side_effects WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if row is not None:
                return {**json.loads(row[0]), "replayed": True}, True

            result = effect()
            self.conn.execute(
                "INSERT INTO side_effects "
                "(idempotency_key, tool, args_json, applied_at, result_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    idempotency_key,
                    tool,
                    canonical_json(args),
                    format_iso(self.clock.now()),
                    canonical_json(result),
                ),
            )
        return {**result, "replayed": False}, False

    # -- job physics (§9.3.5) --------------------------------------------------

    def run_job(
        self, job_id: str, business_date: str, params: dict[str, Any], *, from_not_run_only: bool
    ) -> dict[str, Any]:
        job = self.get_job(job_id)
        if job is None:
            raise KeyError(f"unknown job: {job_id}")

        if from_not_run_only:
            if job["status"] != "NOT_RUN":
                return {"outcome": "INVALID_STATE", "run_id": None}
        elif job["status"] == "SUCCESS":
            return {"outcome": "ALREADY_SUCCEEDED", "run_id": job["last_run_id"]}

        n_prior = self.conn.execute(
            "SELECT COUNT(*) FROM job_runs WHERE job_id = ?", (job_id,)
        ).fetchone()[0]
        run_id = f"{job_id}-r{n_prior}"
        started = self.clock.now()
        self.clock.advance(job["duration_s"])
        ended = self.clock.now()

        blockers = json.loads(job["blockers_json"] or "[]")
        succeeded = all(self.evaluate(b, params=params) for b in blockers)
        status = "SUCCESS" if succeeded else "FAILED"
        exit_code = 0 if succeeded else (job["exit_code"] or 1)
        error = None if succeeded else job["error"]

        with self.atomic():
            self.conn.execute(
                "INSERT INTO job_runs (run_id, job_id, trigger, started_at, ended_at, status, "
                "exit_code, params_json) VALUES (?, ?, 'agent', ?, ?, ?, ?, ?)",
                (
                    run_id,
                    job_id,
                    format_iso(started),
                    format_iso(ended),
                    status,
                    exit_code,
                    canonical_json(params),
                ),
            )
            self.conn.execute(
                "UPDATE jobs SET status = ?, exit_code = ?, error = ?, last_run_id = ?, "
                "params_json = ? WHERE job_id = ?",
                (status, exit_code, error, run_id, canonical_json(params), job_id),
            )
            seq_lines = self._outcome_log_lines(job_id, run_id, started, succeeded, error)
            for line in seq_lines:
                self.conn.execute(
                    "INSERT INTO log_lines (job_id, run_id, seq, ts, level, logger, msg) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        job_id,
                        run_id,
                        line.seq,
                        format_iso(line.ts),
                        line.level,
                        line.logger,
                        line.msg,
                    ),
                )
            if succeeded:
                for on_success in json.loads(job["on_success_json"] or "[]"):
                    self._apply_on_success(on_success)

        outcome = "SUCCEEDED" if succeeded else "FAILED"
        return {"outcome": outcome, "run_id": run_id}

    def _apply_on_success(self, effect: dict[str, Any]) -> None:
        if effect.get("type") == "recon_clean":
            self.conn.execute(
                "UPDATE reconciliation SET unsettled_count = 0 WHERE business_date = ?",
                (str(effect["business_date"]),),
            )

    def _outcome_log_lines(
        self, job_id: str, run_id: str, started: datetime, succeeded: bool, error: str | None
    ) -> list[Any]:
        if succeeded:
            signals = [
                LogSignal(
                    pos=0.9, level="INFO", logger=f"{job_id}.main", msg="run completed successfully"
                )
            ]
            return generate_log_lines(
                job_id=job_id,
                run_id=run_id,
                seed=hash(run_id) % 10_000,
                start=started,
                noise_lines=20,
                signals=signals,
                red_herrings=[],
            )
        signals = [
            LogSignal(pos=0.9, level="ERROR", logger=f"{job_id}.main", msg=error or "job failed"),
        ]
        return generate_log_lines(
            job_id=job_id,
            run_id=run_id,
            seed=hash(run_id) % 10_000,
            start=started,
            noise_lines=40,
            signals=signals,
            red_herrings=[],
        )

    # -- other write effects (§9.3.5) ------------------------------------------

    def purge_temp_files(self, host: str, path: str) -> dict[str, Any]:
        if path != "/batch/tmp":
            pct_after = self.get_latest_metric(host, "disk_used_pct") or 0.0
            return {"freed_mb": 0, "disk_used_pct_after": pct_after}
        pct_after = 55.0
        self.conn.execute(
            "INSERT INTO metrics (target, metric, ts, value) VALUES (?, 'disk_used_pct', ?, ?)",
            (host, format_iso(self.clock.now()), pct_after),
        )
        return {"freed_mb": 4096, "disk_used_pct_after": pct_after}

    def restart_service(self, service: str) -> dict[str, Any]:
        self.conn.execute(
            "UPDATE services SET status = 'healthy', pool_in_use = 0 WHERE service = ?",
            (service,),
        )
        svc = self.get_service(service)
        return {"status_after": "healthy", "pool_max_after": svc["pool_max"] if svc else None}

    def kill_db_session(self, db: str, pid: int) -> dict[str, Any]:
        session = self.conn.execute(
            "SELECT * FROM db_sessions WHERE db = ? AND pid = ?", (db, pid)
        ).fetchone()
        if session is None:
            return {"killed": False}
        self.conn.execute("DELETE FROM db_sessions WHERE db = ? AND pid = ?", (db, pid))
        if session["blocking"]:
            self.conn.execute(
                "UPDATE db_sessions SET waiting_on = NULL, blocking = 0 "
                "WHERE db = ? AND waiting_on = ?",
                (db, pid),
            )
        return {"killed": True}

    def refresh_reference_data(self, dataset: str, business_date: str) -> dict[str, Any]:
        self.conn.execute(
            "UPDATE reference_data SET as_of = ? WHERE dataset = ?", (str(business_date), dataset)
        )
        return {"as_of_after": str(business_date)}

    def renew_certificate(self, endpoint: str) -> dict[str, Any]:
        not_after = format_iso(self.clock.now() + timedelta(days=365))
        self.conn.execute(
            "UPDATE certificates SET not_after = ? WHERE endpoint = ?", (not_after, endpoint)
        )
        return {"not_after_after": not_after}

    def request_file_retransmission(
        self, source: str, file_type: str, business_date: str
    ) -> dict[str, Any]:
        f = self.get_file(source, file_type, business_date)
        if f is None or f["expected_by"] is None:
            return {"status": "NOT_PUBLISHED_YET", "eta": None}
        if f["checksum_ok"]:
            return {"status": "SCHEDULED", "eta": f["arrives_at"]}
        eta = format_iso(self.clock.now() + timedelta(seconds=f["retransmit_delay_s"]))
        self.conn.execute(
            "UPDATE files SET arrives_at = ?, checksum_ok = 1 "
            "WHERE source = ? AND file_type = ? AND business_date = ?",
            (eta, source, file_type, str(business_date)),
        )
        return {"status": "SCHEDULED", "eta": eta}

    def move_message_to_dlq(self, queue: str, message_id: str) -> dict[str, Any]:
        q = self.get_queue(queue)
        if q is None or q["head_message_id"] != message_id:
            return {"moved": False, "lag_after": q["lag"] if q else 0}
        self.conn.execute(
            "UPDATE queues SET head_message_id = ?, head_failures = 0, dlq_depth = dlq_depth + 1, "
            "lag = lag - 1 WHERE queue = ?",
            (f"m-{int(message_id.split('-')[1]) + 1}", queue),
        )
        updated = self.get_queue(queue)
        lag_after = updated["lag"] if updated else 0
        return {"moved": True, "lag_after": lag_after}

    def rollback_config(self, change_id: str) -> dict[str, Any]:
        change = self.get_change(change_id)
        if change is None:
            return {"rolled_back": False}
        self.conn.execute("UPDATE changes SET rolled_back = 1 WHERE change_id = ?", (change_id,))
        inverse = json.loads(change["inverse_json"] or "{}")
        for service, patch in inverse.items():
            for key, value in patch.items():
                if key == "pool_max":
                    self.conn.execute(
                        "UPDATE services SET pool_max = ? WHERE service = ?", (value, service)
                    )
        return {"rolled_back": True}
