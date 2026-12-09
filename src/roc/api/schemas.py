"""Request/response shapes for the API (§9.14.2). Thin Pydantic wrappers — the domain models
(`RunConfig`, `ApprovalRequest`, ...) stay the source of truth; these just pin the wire contract.
"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class StartRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scenario_id: str
    fault_profile: str = "none"
    healing: bool | None = None
    prompt_set: str | None = None
    approver: Literal["human", "auto", "scripted"] = "auto"
    seed: int = 1


class StartRunResponse(BaseModel):
    run_id: str
    thread_id: str


class RunSummary(BaseModel):
    thread_id: str
    run_id: str
    scenario_id: str
    status: str
    fault_profile: str
    healing: bool
    approver: str
    created_at: str
    updated_at: str


class AcceptedResponse(BaseModel):
    accepted: bool = True


class ApprovalDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approved", "rejected"]
    approver: str
    comment: str | None = None


class HaltRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: bool
    reason: str | None = None


class HaltStatus(BaseModel):
    on: bool
    reason: str | None = None
    since: str | None = None


class ScenarioSummary(BaseModel):
    id: str
    title: str
    difficulty: str
    family: str


class RunSetSummary(BaseModel):
    run_set_id: str
    kind: str
    llm_mode: str
    created_at: str
    n_runs: int
    n_resolved: int


class RunSetDetail(RunSetSummary):
    records: list[dict[str, Any]]


class AuditEvent(BaseModel):
    seq: int
    ts_utc: str
    event_type: str
    actor: str
    thread_id: str | None
    payload_json: str
    trace_id: str | None = None
    span_id: str | None = None


class AppConfig(BaseModel):
    """`GET /api/config`: just enough of `harness.yaml` for the console chrome — the trace id
    copy button's Phoenix link (§9.14.3) and nothing else; everything that drives agent
    behaviour stays server-side."""

    project: str
    phoenix_ui_url: str


class RunSnapshot(BaseModel):
    """`GET /api/runs/{thread_id}`: the checkpointed `IncidentState`, as-is, plus the run's
    stored status and whatever the graph has queued to run next."""

    model_config = ConfigDict(extra="allow")
    thread_id: str
    run_id: str
    status: str
    next: list[str] = []
    created_at: datetime | None = None
    updated_at: datetime | None = None
