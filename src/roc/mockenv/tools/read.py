"""The 12 READ tools (§9.3.4). Pure functions ``(world, args) -> result``: no side effects."""

import json
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from roc.mockenv.world import World


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Result(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- get_job_status


class GetJobStatusArgs(_Args):
    job_id: str
    business_date: date


class GetJobStatusResult(_Result):
    status: Literal["SUCCESS", "FAILED", "RUNNING", "NOT_RUN"]
    exit_code: int | None
    error_summary: str | None
    last_run_id: str | None
    host: str | None
    params: dict[str, Any]
    started_at: str | None
    ended_at: str | None


def get_job_status(world: World, args: GetJobStatusArgs) -> GetJobStatusResult:

    job = world.get_job(args.job_id)
    if job is None:
        raise KeyError(f"unknown job: {args.job_id}")
    started_at = ended_at = None
    if job["last_run_id"]:
        row = world.conn.execute(
            "SELECT started_at, ended_at FROM job_runs WHERE run_id = ?", (job["last_run_id"],)
        ).fetchone()
        if row:
            started_at, ended_at = row["started_at"], row["ended_at"]
    error = job["error"]
    return GetJobStatusResult(
        status=job["status"],
        exit_code=job["exit_code"],
        error_summary=(error[:200] if error else None),
        last_run_id=job["last_run_id"],
        host=job["host"],
        params=json.loads(job["params_json"] or "{}"),
        started_at=started_at,
        ended_at=ended_at,
    )


# --------------------------------------------------------------------------- fetch_logs


class FetchLogsArgs(_Args):
    job_id: str
    run_id: str | None = None
    max_lines: int = 1000


class LogLineOut(_Result):
    seq: int
    ts: str
    level: str
    logger: str
    msg: str


class FetchLogsResult(_Result):
    lines: list[LogLineOut]
    total: int


def fetch_logs(world: World, args: FetchLogsArgs) -> FetchLogsResult:
    lines, total = world.fetch_logs(args.job_id, args.run_id, args.max_lines)
    return FetchLogsResult(lines=[LogLineOut(**line) for line in lines], total=total)


# --------------------------------------------------------------------------- get_dependency_status


class GetDependencyStatusArgs(_Args):
    job_id: str
    business_date: date


class JobRef(_Result):
    job_id: str
    status: str


class GetDependencyStatusResult(_Result):
    upstream: list[JobRef]
    downstream: list[JobRef]


def get_dependency_status(world: World, args: GetDependencyStatusArgs) -> GetDependencyStatusResult:
    upstream, downstream = world.get_dependency_status(args.job_id)
    return GetDependencyStatusResult(
        upstream=[JobRef(**u) for u in upstream], downstream=[JobRef(**d) for d in downstream]
    )


# --------------------------------------------------------------------------- get_recent_changes


class GetRecentChangesArgs(_Args):
    hours: int = 12


class ChangeOut(_Result):
    change_id: str
    ts: str
    service: str
    summary: str
    author: str
    rolled_back: bool


class GetRecentChangesResult(_Result):
    changes: list[ChangeOut]


def get_recent_changes(world: World, args: GetRecentChangesArgs) -> GetRecentChangesResult:
    changes = world.get_recent_changes(args.hours)
    return GetRecentChangesResult(
        changes=[
            ChangeOut(
                change_id=c["change_id"],
                ts=c["ts"],
                service=c["service"],
                summary=c["summary"],
                author=c["author"],
                rolled_back=bool(c["rolled_back"]),
            )
            for c in changes
        ]
    )


# --------------------------------------------------------------------------- check_file_arrival


class CheckFileArrivalArgs(_Args):
    source: str
    file_type: Literal["obligation", "trades"]
    business_date: date


class CheckFileArrivalResult(_Result):
    present: bool
    expected_by: str | None
    arrived_at: str | None
    size_bytes: int | None
    expected_size: int | None
    checksum_ok: bool | None


def check_file_arrival(world: World, args: CheckFileArrivalArgs) -> CheckFileArrivalResult:
    f = world.get_file(args.source, args.file_type, str(args.business_date))
    if f is None:
        return CheckFileArrivalResult(
            present=False,
            expected_by=None,
            arrived_at=None,
            size_bytes=None,
            expected_size=None,
            checksum_ok=None,
        )
    present = f["arrives_at"] is not None and world.clock.now() >= world.parse_ts(f["arrives_at"])
    return CheckFileArrivalResult(
        present=present,
        expected_by=f["expected_by"],
        arrived_at=f["arrives_at"] if present else None,
        size_bytes=f["size_bytes"],
        expected_size=f["expected_size"],
        checksum_ok=bool(f["checksum_ok"]) if present else None,
    )


# --------------------------------------------------------------------------- query_metrics


class QueryMetricsArgs(_Args):
    target: str
    metric: str
    window_min: int = 60


class MetricPoint(_Result):
    ts: str
    value: float


class QueryMetricsResult(_Result):
    target: str
    metric: str
    latest: float | None
    series: list[MetricPoint]


def query_metrics(world: World, args: QueryMetricsArgs) -> QueryMetricsResult:
    latest = world.get_latest_metric(args.target, args.metric)
    series = world.metric_series(args.target, args.metric, args.window_min)
    return QueryMetricsResult(
        target=args.target,
        metric=args.metric,
        latest=latest,
        series=[MetricPoint(**p) for p in series],
    )


# --------------------------------------------------------------------------- get_service_status


class GetServiceStatusArgs(_Args):
    service: str


class GetServiceStatusResult(_Result):
    status: str
    pool_in_use: int
    pool_max: int


def get_service_status(world: World, args: GetServiceStatusArgs) -> GetServiceStatusResult:
    svc = world.get_service(args.service)
    if svc is None:
        raise KeyError(f"unknown service: {args.service}")
    return GetServiceStatusResult(
        status=svc["status"], pool_in_use=svc["pool_in_use"], pool_max=svc["pool_max"]
    )


# --------------------------------------------------------------------------- list_db_sessions


class ListDbSessionsArgs(_Args):
    db: str


class DbSessionOut(_Result):
    pid: int
    user: str
    state: str
    duration_s: int
    blocking: bool
    waiting_on: int | None
    query: str


class ListDbSessionsResult(_Result):
    sessions: list[DbSessionOut]


def list_db_sessions(world: World, args: ListDbSessionsArgs) -> ListDbSessionsResult:
    sessions = world.list_db_sessions(args.db)
    return ListDbSessionsResult(
        sessions=[
            DbSessionOut(
                pid=s["pid"],
                user=s["user"],
                state=s["state"],
                duration_s=s["duration_s"],
                blocking=bool(s["blocking"]),
                waiting_on=s["waiting_on"],
                query=s["query"],
            )
            for s in sessions
        ]
    )


# --------------------------------------------------------------------------- inspect_queue


class InspectQueueArgs(_Args):
    queue: str


class InspectQueueResult(_Result):
    lag: int
    head_message_id: str
    head_failures: int
    dlq_depth: int


def inspect_queue(world: World, args: InspectQueueArgs) -> InspectQueueResult:
    q = world.get_queue(args.queue)
    if q is None:
        raise KeyError(f"unknown queue: {args.queue}")
    return InspectQueueResult(
        lag=q["lag"],
        head_message_id=q["head_message_id"],
        head_failures=q["head_failures"],
        dlq_depth=q["dlq_depth"],
    )


# --------------------------------------------------------------------------- check_certificate


class CheckCertificateArgs(_Args):
    endpoint: str


class CheckCertificateResult(_Result):
    subject: str
    not_after: str
    expired: bool
    days_left: float


def check_certificate(world: World, args: CheckCertificateArgs) -> CheckCertificateResult:
    cert = world.get_certificate(args.endpoint)
    if cert is None:
        raise KeyError(f"unknown endpoint: {args.endpoint}")
    not_after = world.parse_ts(cert["not_after"])
    delta = (not_after - world.clock.now()).total_seconds() / 86400
    return CheckCertificateResult(
        subject=cert["subject"], not_after=cert["not_after"], expired=delta < 0, days_left=delta
    )


# --------------------------------------------------------------------- get_reference_data_status


class GetReferenceDataStatusArgs(_Args):
    dataset: str


class GetReferenceDataStatusResult(_Result):
    as_of: str
    rows: int
    stale: bool


def get_reference_data_status(
    world: World, args: GetReferenceDataStatusArgs
) -> GetReferenceDataStatusResult:
    ref = world.get_reference_data(args.dataset)
    if ref is None:
        raise KeyError(f"unknown dataset: {args.dataset}")
    stale = str(ref["as_of"]) < world.business_date()
    return GetReferenceDataStatusResult(as_of=ref["as_of"], rows=ref["rows"], stale=stale)


# --------------------------------------------------------------------------- check_reconciliation


class CheckReconciliationArgs(_Args):
    business_date: date


class CheckReconciliationResult(_Result):
    unsettled_count: int
    breaks: int
    status: Literal["CLEAN", "UNSETTLED"]


def check_reconciliation(world: World, args: CheckReconciliationArgs) -> CheckReconciliationResult:
    recon = world.get_reconciliation(str(args.business_date))
    if recon is None:
        raise KeyError(f"no reconciliation record for {args.business_date}")
    status: Literal["CLEAN", "UNSETTLED"] = (
        "CLEAN" if recon["unsettled_count"] == 0 else "UNSETTLED"
    )
    return CheckReconciliationResult(
        unsettled_count=recon["unsettled_count"], breaks=recon["breaks"], status=status
    )
