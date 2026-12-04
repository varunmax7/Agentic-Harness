from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from roc.domain.plan import PlanStep


class ApprovalAction(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    step_index: int
    tool: str
    args: dict[str, Any]
    risk: Literal["low", "medium", "high"]
    action_hash: str
    idempotency_key: str


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    approval_id: str
    incident_id: str
    thread_id: str
    plan_id: str
    runbook_id: str
    diagnosis_summary: str
    actions: list[ApprovalAction]
    checks: list[PlanStep]
    evidence_refs: list[str]
    rollback: str
    requested_at: datetime


class ApprovalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    approval_id: str
    decision: Literal["approved", "rejected"]
    approver: str = Field(min_length=2)
    comment: str | None = None
    decided_at: datetime
