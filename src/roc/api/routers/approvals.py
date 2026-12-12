"""`GET /api/approvals`, `POST /api/approvals/{approval_id}` (§9.14.2)."""

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from roc.api import service
from roc.api.auth import Principal, require_approver, require_viewer
from roc.api.deps import get_var_dir, get_worker
from roc.api.schemas import AcceptedResponse, ApprovalDecisionRequest
from roc.api.worker import RunWorker

router = APIRouter(prefix="/approvals", tags=["approvals"])


@router.get("")
def list_approvals(
    status: str | None = None,
    var_dir: Path = Depends(get_var_dir),
    _viewer: Principal = Depends(require_viewer),
) -> list[dict[str, Any]]:
    return service.list_approvals(status, var_dir)


@router.post("/{approval_id}")
def decide(
    approval_id: str,
    req: ApprovalDecisionRequest,
    worker: RunWorker = Depends(get_worker),
    var_dir: Path = Depends(get_var_dir),
    approver: Principal = Depends(require_approver),
) -> AcceptedResponse:
    """Record a human decision on a plan (I2/I9).

    The name written to the `approvals` table and the audit chain is the *authenticated*
    one, never the request body's: a client that could name its own approver would make the
    governance record ("decided by <x>") unfalsifiable. With auth off the body still supplies
    it, which is the local single-operator case `v1.0` was built for.
    """
    # Whose name this would be recorded under is settled before the store is touched: it
    # needs no I/O, and "you cannot approve as someone else" is a clearer answer than a 404
    # about an id the caller may have got right.
    recorded_as = service.resolve_approver(approver, req.approver)
    if not service.approval_exists(approval_id, var_dir):
        raise HTTPException(status_code=404, detail=f"no approval {approval_id!r}")
    worker.decide(approval_id, req.decision, recorded_as, req.comment)
    return AcceptedResponse()
