from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from roc.domain.enums import RootCause


class Affected(BaseModel):
    """Identifiers copied verbatim from evidence; all optional."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    job_id: str | None = None
    host: str | None = None
    service: str | None = None
    db: str | None = None
    session_pid: int | None = None
    source: str | None = None
    file_type: Literal["obligation", "trades"] | None = None
    dataset: str | None = None
    endpoint: str | None = None
    queue: str | None = None
    message_id: str | None = None
    change_id: str | None = None


class Diagnosis(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    root_cause: RootCause
    summary: str = Field(max_length=600)
    evidence_refs: list[str] = Field(min_length=1)  # must exist (semantic validator)
    affected: Affected
    confidence: float = Field(ge=0, le=1)
    alternatives: list[RootCause] = Field(default_factory=list)
