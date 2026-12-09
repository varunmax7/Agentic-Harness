"""`GET /api/approvals`, `POST /api/approvals/{approval_id}` (§9.14.2)."""

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from roc.api import service
from roc.api.deps import get_var_dir, get_worker
from roc.api.schemas import AcceptedResponse, ApprovalDecisionRequest
from roc.api.worker import RunWorker

router = APIRouter(prefix="/approvals", tags=["approvals"])


@router.get("")
def list_approvals(
    status: str | None = None, var_dir: Path = Depends(get_var_dir)
) -> list[dict[str, Any]]:
    return service.list_approvals(status, var_dir)


@router.post("/{approval_id}")
def decide(
    approval_id: str,
    req: ApprovalDecisionRequest,
    worker: RunWorker = Depends(get_worker),
    var_dir: Path = Depends(get_var_dir),
) -> AcceptedResponse:
    if not service.approval_exists(approval_id, var_dir):
        raise HTTPException(status_code=404, detail=f"no approval {approval_id!r}")
    worker.decide(approval_id, req.decision, req.approver, req.comment)
    return AcceptedResponse()
