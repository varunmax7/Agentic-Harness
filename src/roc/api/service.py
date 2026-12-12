"""The queries and small bits of business logic each route handler needs. Kept out of the
routers so the SQL and file-path conventions live in one place: `harness.db` tables are the
source of truth for everything here except the checkpointed graph state (§P6.1) and the
`var/eval` / `var/reports` files P9/P8's own writers already produce.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from langgraph.checkpoint.sqlite import SqliteSaver

from roc.api.schemas import StartRunRequest
from roc.api.worker import RunWorker
from roc.domain.run import RunConfig
from roc.eval import matrix
from roc.graph.build import build_graph
from roc.graph.deps import build_deps
from roc.harness import audit
from roc.harness.audit import NullAuditCtx
from roc.harness.db import HarnessConn, open_harness_db
from roc.knowledge.scenarios import load_all_scenarios
from roc.runtime.runner import NoSuchRun, load_run_config, make_run_config
from roc.settings import get_settings

NON_RECOVERABLE_STATUSES = frozenset({"RESOLVED", "ESCALATED", "FAILED", "AWAITING_APPROVAL"})


def _var_dir(var_dir: Path | None) -> Path:
    return var_dir or get_settings().var_dir


def _harness_conn(var_dir: Path | None) -> HarnessConn:
    return open_harness_db(_var_dir(var_dir))


# -- scenarios ---------------------------------------------------------------


def app_config() -> dict[str, str]:
    """`GET /api/config`: the Phoenix project/UI URL for the incident detail page's trace-id
    link (§9.14.3) — derived from `harness.yaml`'s OTLP `phoenix_endpoint`
    (`.../v1/traces` -> Phoenix's own UI serves the same host)."""
    from roc.config import DEFAULT_CONFIG_DIR, build_config

    observability = build_config(DEFAULT_CONFIG_DIR).harness.observability
    ui_base = observability.phoenix_endpoint.removesuffix("/v1/traces")
    return {
        "project": observability.project,
        "phoenix_ui_url": f"{ui_base}/projects",
    }


def resolve_approver(principal: Any, requested: str | None) -> str:
    """Whose name goes in the `approvals` table and the audit chain.

    With auth on, the verified email — a request body cannot name its own approver, or
    "approved by <x>" would prove nothing. A body that names *someone else* is refused
    rather than silently overridden, so a mismatch surfaces as an error the caller can see
    instead of a quietly rewritten record. With auth off (loopback, `v1.0`'s shape) the body
    supplies it, because there is no identity to take it from.
    """
    from roc.api.auth import LOCAL_OPERATOR, auth_mode

    if auth_mode() == "off" or principal == LOCAL_OPERATOR:
        return requested or LOCAL_OPERATOR.email
    authenticated = principal.email or principal.subject
    if requested and requested.strip().lower() != authenticated.strip().lower():
        raise HTTPException(
            status_code=403,
            detail=(
                f"cannot record an approval as {requested!r} while signed in as {authenticated!r}"
            ),
        )
    return str(authenticated)


def list_scenarios() -> list[dict[str, str]]:
    return [
        {"id": s.id, "title": s.title, "difficulty": s.difficulty, "family": s.family}
        for s in sorted(load_all_scenarios().values(), key=lambda s: s.id)
    ]


# -- runs ----------------------------------------------------------------------


def start_run(req: StartRunRequest, worker: RunWorker) -> RunConfig:
    run_cfg = make_run_config(
        req.scenario_id,
        approver=req.approver,
        faults=req.fault_profile,
        healing=req.healing,
        prompts=req.prompt_set,
        seed=req.seed,
    )
    worker.start_run(run_cfg)
    return run_cfg


def list_runs(status: str | None, var_dir: Path | None) -> list[dict[str, Any]]:
    conn = _harness_conn(var_dir)
    try:
        if status is None:
            rows = conn.execute("SELECT * FROM runs ORDER BY created_at DESC").fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM runs WHERE status = ? ORDER BY created_at DESC", (status,)
            ).fetchall()
    finally:
        conn.close()

    summaries = []
    for row in rows:
        cfg = json.loads(row["run_config_json"])
        summaries.append(
            {
                "thread_id": row["thread_id"],
                "run_id": row["run_id"],
                "scenario_id": cfg["scenario_id"],
                "status": row["status"],
                "fault_profile": cfg["fault_profile"],
                "healing": cfg["healing"],
                "approver": cfg["approver"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
        )
    return summaries


def thread_exists(thread_id: str, var_dir: Path | None) -> bool:
    conn = _harness_conn(var_dir)
    try:
        row = conn.execute("SELECT 1 FROM runs WHERE thread_id = ?", (thread_id,)).fetchone()
    finally:
        conn.close()
    return row is not None


def get_run_snapshot(thread_id: str, var_dir: Path | None) -> dict[str, Any] | None:
    """The checkpointed `IncidentState` plus the `runs` row's bookkeeping — same view
    `roc state show` prints, shaped for JSON."""
    try:
        run_cfg = load_run_config(thread_id, var_dir=_var_dir(var_dir))
    except NoSuchRun:
        return None

    conn = _harness_conn(var_dir)
    try:
        row = conn.execute(
            "SELECT status, created_at, updated_at FROM runs WHERE thread_id = ?", (thread_id,)
        ).fetchone()
    finally:
        conn.close()

    deps = build_deps(run_cfg, var_dir=_var_dir(var_dir))
    try:
        with SqliteSaver.from_conn_string(str(deps.var_dir / "checkpoints.db")) as saver:
            snapshot = (
                build_graph(deps)
                .compile(checkpointer=saver)
                .get_state({"configurable": {"thread_id": thread_id}})
            )
    finally:
        deps.close()

    values = dict(snapshot.values) if isinstance(snapshot.values, dict) else {}
    return {
        **values,
        "thread_id": thread_id,
        "run_id": run_cfg.run_id,
        "status": row["status"] if row is not None else values.get("status", ""),
        "next": list(snapshot.next or ()),
        "created_at": row["created_at"] if row is not None else None,
        "updated_at": row["updated_at"] if row is not None else None,
    }


def recovery_sweep(worker: RunWorker, var_dir: Path | None) -> list[str]:
    """Startup recovery (§P10.1): resume every run that is neither terminal nor awaiting a
    human decision — a run left mid-flight by a server restart or crash."""
    conn = _harness_conn(var_dir)
    try:
        rows = conn.execute(
            f"SELECT thread_id FROM runs WHERE status NOT IN "
            f"({','.join('?' for _ in NON_RECOVERABLE_STATUSES)})",
            tuple(NON_RECOVERABLE_STATUSES),
        ).fetchall()
    finally:
        conn.close()
    thread_ids = [str(row["thread_id"]) for row in rows]
    for thread_id in thread_ids:
        worker.resume_thread(thread_id)
    return thread_ids


# -- audit events (SSE) ---------------------------------------------------------


def events_since(conn: HarnessConn, thread_id: str, since_seq: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT seq, ts_utc, event_type, actor, thread_id, payload_json, trace_id, span_id "
        "FROM audit_events WHERE thread_id = ? AND seq > ? ORDER BY seq ASC",
        (thread_id, since_seq),
    ).fetchall()
    return [dict(row) for row in rows]


# -- approvals -------------------------------------------------------------------


def list_approvals(status: str | None, var_dir: Path | None) -> list[dict[str, Any]]:
    conn = _harness_conn(var_dir)
    try:
        if status is None:
            rows = conn.execute(
                "SELECT request_json FROM approvals ORDER BY requested_at"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT request_json FROM approvals WHERE status = ? ORDER BY requested_at",
                (status,),
            ).fetchall()
    finally:
        conn.close()
    return [json.loads(row["request_json"]) for row in rows]


def approval_exists(approval_id: str, var_dir: Path | None) -> bool:
    conn = _harness_conn(var_dir)
    try:
        row = conn.execute(
            "SELECT 1 FROM approvals WHERE approval_id = ?", (approval_id,)
        ).fetchone()
    finally:
        conn.close()
    return row is not None


# -- evaluation run sets ---------------------------------------------------------


def list_run_sets(var_dir: Path | None) -> list[dict[str, Any]]:
    base = _var_dir(var_dir) / "eval"
    if not base.exists():
        return []
    summaries = []
    for path in sorted(base.iterdir(), reverse=True):
        summary = matrix.read_summary(path.name, _var_dir(var_dir))
        if summary is not None:
            summaries.append(summary)
    return summaries


def get_run_set(run_set_id: str, var_dir: Path | None) -> dict[str, Any] | None:
    summary = matrix.read_summary(run_set_id, _var_dir(var_dir))
    if summary is None:
        return None
    return {**summary, "records": matrix.load_records(run_set_id, _var_dir(var_dir))}


# -- reports ----------------------------------------------------------------------


def get_report(incident_id: str, var_dir: Path | None) -> str | None:
    path = _var_dir(var_dir) / "reports" / f"{incident_id}.md"
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8")


# -- admin / halt ------------------------------------------------------------------


def halt_status(var_dir: Path | None) -> dict[str, Any]:
    halt_file = _var_dir(var_dir) / "HALT"
    if not halt_file.exists():
        return {"on": False, "reason": None, "since": None}
    first_line = (
        halt_file.read_text(encoding="utf-8").splitlines()[0] if halt_file.stat().st_size else ""
    )
    since, _, reason = first_line.partition(" ")
    return {"on": True, "reason": reason or None, "since": since or None}


def set_halt(on: bool, reason: str | None, var_dir: Path | None) -> dict[str, Any]:
    base = _var_dir(var_dir)
    base.mkdir(parents=True, exist_ok=True)
    halt_file = base / "HALT"
    conn = _harness_conn(var_dir)
    try:
        if on:
            halt_file.write_text(
                f"{datetime.now(UTC).isoformat()} {reason or ''}\n", encoding="utf-8"
            )
            audit.emit(conn, "halted", {"reason": reason}, "human:api", NullAuditCtx())
        else:
            existed = halt_file.exists()
            halt_file.unlink(missing_ok=True)
            audit.emit(conn, "unhalted", {"was_set": existed}, "human:api", NullAuditCtx())
    finally:
        conn.close()
    return halt_status(var_dir)


__all__ = [
    "app_config",
    "list_scenarios",
    "start_run",
    "list_runs",
    "thread_exists",
    "get_run_snapshot",
    "recovery_sweep",
    "events_since",
    "list_approvals",
    "approval_exists",
    "list_run_sets",
    "get_run_set",
    "get_report",
    "halt_status",
    "set_halt",
]
