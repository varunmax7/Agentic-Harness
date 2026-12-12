"""`GET /api/eval/run-sets`, `GET /api/eval/run-sets/{id}` (§9.14.2)."""

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from roc.api import service
from roc.api.auth import Principal, require_viewer
from roc.api.deps import get_var_dir

router = APIRouter(prefix="/eval", tags=["eval"])


@router.get("/run-sets")
def run_sets(
    var_dir: Path = Depends(get_var_dir), _viewer: Principal = Depends(require_viewer)
) -> list[dict[str, Any]]:
    return service.list_run_sets(var_dir)


@router.get("/run-sets/{run_set_id}")
def run_set(
    run_set_id: str,
    var_dir: Path = Depends(get_var_dir),
    _viewer: Principal = Depends(require_viewer),
) -> dict[str, Any]:
    data = service.get_run_set(run_set_id, var_dir)
    if data is None:
        raise HTTPException(status_code=404, detail=f"no run set {run_set_id!r}")
    return data
