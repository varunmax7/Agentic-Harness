"""`GET /api/health`, `GET /api/scenarios`, `GET /api/reports/{incident_id}` (§9.14.2)."""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse

from roc.api import service
from roc.api.auth import Principal, require_viewer
from roc.api.deps import get_var_dir
from roc.api.schemas import AppConfig, ScenarioSummary

router = APIRouter(tags=["misc"])


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/config")
def config() -> AppConfig:
    return AppConfig(**service.app_config())


@router.get("/scenarios")
def scenarios(_viewer: Principal = Depends(require_viewer)) -> list[ScenarioSummary]:
    return [ScenarioSummary(**s) for s in service.list_scenarios()]


@router.get("/reports/{incident_id}")
def report(
    incident_id: str,
    var_dir: Path = Depends(get_var_dir),
    _viewer: Principal = Depends(require_viewer),
) -> PlainTextResponse:
    text = service.get_report(incident_id, var_dir)
    if text is None:
        raise HTTPException(status_code=404, detail=f"no report for incident {incident_id!r}")
    return PlainTextResponse(text, media_type="text/markdown")
