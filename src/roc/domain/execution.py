from typing import Any

from pydantic import BaseModel, ConfigDict


class ExecutedAction(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    step_index: int
    tool: str
    args: dict[str, Any]
    idempotency_key: str
    approval_id: str
    ok: bool
    replayed: bool
    attempts: int
    result: dict[str, Any]


class VerificationCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    tool: str
    args: dict[str, Any]
    expected: dict[str, Any]
    observed: dict[str, Any]
    passed: bool


class Verification(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    passed: bool
    checks: list[VerificationCheck]
