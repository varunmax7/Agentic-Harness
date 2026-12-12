"""`POST/GET /api/runs`, `GET /api/runs/{thread_id}`, its SSE event stream, and
`POST /api/runs/{thread_id}/resume` (§9.14.2).
"""

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sse_starlette.sse import EventSourceResponse

from roc.api import service
from roc.api.auth import Principal, require_approver, require_viewer
from roc.api.deps import get_var_dir, get_worker
from roc.api.schemas import AcceptedResponse, RunSummary, StartRunRequest, StartRunResponse
from roc.api.worker import RunWorker
from roc.harness.db import open_harness_db

router = APIRouter(prefix="/runs", tags=["runs"])

_POLL_INTERVAL_S = 1.0


@router.post("")
def start_run(
    req: StartRunRequest,
    worker: RunWorker = Depends(get_worker),
    _viewer: Principal = Depends(require_viewer),
) -> StartRunResponse:
    run_cfg = service.start_run(req, worker)
    return StartRunResponse(run_id=run_cfg.run_id, thread_id=run_cfg.thread_id)


@router.get("")
def list_runs(
    status: str | None = None,
    var_dir: Path = Depends(get_var_dir),
    _viewer: Principal = Depends(require_viewer),
) -> list[RunSummary]:
    return [RunSummary(**row) for row in service.list_runs(status, var_dir)]


@router.get("/{thread_id}")
def get_run(
    thread_id: str,
    var_dir: Path = Depends(get_var_dir),
    _viewer: Principal = Depends(require_viewer),
) -> dict[str, Any]:
    snapshot = service.get_run_snapshot(thread_id, var_dir)
    if snapshot is None:
        raise HTTPException(status_code=404, detail=f"no run for thread {thread_id!r}")
    return snapshot


@router.post("/{thread_id}/resume")
def resume_run(
    thread_id: str,
    worker: RunWorker = Depends(get_worker),
    var_dir: Path = Depends(get_var_dir),
    _approver: Principal = Depends(require_approver),
) -> AcceptedResponse:
    if not service.thread_exists(thread_id, var_dir):
        raise HTTPException(status_code=404, detail=f"no run for thread {thread_id!r}")
    worker.resume_thread(thread_id)
    return AcceptedResponse()


@router.get("/{thread_id}/events")
async def run_events(
    thread_id: str, request: Request, var_dir: Path = Depends(get_var_dir)
) -> EventSourceResponse:
    """SSE stream of this thread's audit events, polling `audit_events` by `seq` (§9.14.2).
    `Last-Event-ID` (set automatically by browser `EventSource` on reconnect) resumes from
    where the client left off instead of replaying the whole history."""
    if not service.thread_exists(thread_id, var_dir):
        raise HTTPException(status_code=404, detail=f"no run for thread {thread_id!r}")

    last_event_id = request.headers.get("last-event-id")
    since = int(last_event_id) if last_event_id else 0

    async def generator() -> Any:
        nonlocal since
        conn = open_harness_db(var_dir)
        try:
            while True:
                if await request.is_disconnected():
                    break
                for row in service.events_since(conn, thread_id, since):
                    since = row["seq"]
                    yield {"event": "audit", "id": str(row["seq"]), "data": json.dumps(row)}
                await asyncio.sleep(_POLL_INTERVAL_S)
        finally:
            conn.close()

    return EventSourceResponse(generator())
