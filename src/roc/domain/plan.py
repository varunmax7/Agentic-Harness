from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class PlanStepOut(BaseModel):
    """What the LLM returns per step."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["check", "action"]
    tool: str
    args: dict[str, Any]
    rationale: str


class PlanLLMOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    runbook_id: str = Field(pattern=r"^RB-\d{2}$")
    steps: list[PlanStepOut] = Field(min_length=1, max_length=6)
    expected_outcome: str
    rollback: str


class PlanStep(PlanStepOut):
    """The harness adds the index and the runbook's until/wait for checks."""

    index: int
    until: dict[str, Any] | None = None
    wait: dict[str, Any] | None = None


class RemediationPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    plan_id: str
    attempt: int
    runbook_id: str
    steps: list[PlanStep]
    expected_outcome: str
    rollback: str


class PlanValidation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ok: bool
    errors: list[str]
    write_step_indexes: list[int]
