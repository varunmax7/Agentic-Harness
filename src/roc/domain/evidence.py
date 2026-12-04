from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from roc.domain.enums import RootCause


class Evidence(BaseModel):
    """One per logical read call, ok or not."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    evidence_id: str  # "E1", "E2", … per incident, never reused
    tool: str
    args: dict[str, Any]
    ok: bool
    summary: str = Field(max_length=300)  # built deterministically, not by the LLM
    data: dict[str, Any]  # validated tool result ({} when not ok)
    digest: str | None
    attempts: int
    collected_at_sim: datetime


class ToolErrorRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tool: str
    args: dict[str, Any]
    error_type: str
    message: str
    attempts: int
    final: bool
    required: bool


class ProbeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tool: str
    args: dict[str, Any]
    reason: str


class TriageOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    probes: list[ProbeRequest] = Field(max_length=3)
    hypotheses: list[RootCause] = Field(max_length=3)
