from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from roc.domain.approval import ApprovalDecision
from roc.domain.enums import EscalationReason, HealingEventType, RootCause
from roc.domain.execution import ExecutedAction, Verification


class EscalationPacket(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    reason: EscalationReason
    summary: str
    tried: list[str]
    executed_actions: list[ExecutedAction]
    evidence_refs: list[str]
    open_questions: list[str]


class ReportNarrative(BaseModel):
    """The only LLM-written part of a report."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str
    summary: str
    root_cause_explanation: str
    lessons: list[str] = Field(max_length=5)
    prevention: list[str] = Field(max_length=5)
    cert_in_reportable: bool
    cert_in_rationale: str


class TimelineEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    at_sim: datetime
    at_wall: datetime
    actor: str
    event: str
    detail: str


class IncidentReport(BaseModel):
    """Facts come from the harness, never from the LLM."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    incident_id: str
    outcome: Literal["RESOLVED", "ESCALATED"]
    severity: str
    business_date: date
    detected_at: datetime
    closed_at: datetime
    sim_mttr_s: float
    root_cause: RootCause | None
    runbook_id: str | None
    narrative: ReportNarrative
    timeline: list[TimelineEntry]
    actions: list[ExecutedAction]
    approvals: list[ApprovalDecision]
    verification: Verification | None
    escalation: EscalationPacket | None
    healing_summary: dict[str, int]
    ai_involvement: dict[str, Any]  # models_served, prompt_versions, prompt_hashes, human_overrides


class HealingEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: HealingEventType
    target: str
    detail: str
    at_sim: datetime


class MemoryHit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    incident_id: str
    summary: str
    root_cause: RootCause
    runbook_id: str
    distance: float
    source: Literal["seed", "live"]
