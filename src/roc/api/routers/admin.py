"""`GET/PUT /api/admin/halt` — the chaos panel's kill switch (§9.14.2, I13)."""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException

from roc.api import service
from roc.api.auth import Principal, require_approver, require_viewer
from roc.api.deps import get_var_dir
from roc.api.schemas import HaltRequest, HaltStatus

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/halt")
def get_halt(
    var_dir: Path = Depends(get_var_dir), _viewer: Principal = Depends(require_viewer)
) -> HaltStatus:
    return HaltStatus(**service.halt_status(var_dir))


@router.put("/halt")
def put_halt(
    req: HaltRequest,
    var_dir: Path = Depends(get_var_dir),
    _approver: Principal = Depends(require_approver),
) -> HaltStatus:
    if req.on and not req.reason:
        raise HTTPException(status_code=422, detail="reason is required to set the HALT switch")
    return HaltStatus(**service.set_halt(req.on, req.reason, var_dir))
