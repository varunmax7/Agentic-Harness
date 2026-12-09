from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class RunConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    thread_id: str
    incident_id: str
    scenario_id: str
    fault_profile: str
    healing: bool
    disable_mechanism: Literal["retry", "breaker", "repair", "fallback"] | None = None
    prompt_set: str
    approver: Literal["human", "auto", "scripted"]
    seed: int
    llm_mode: Literal["live", "oracle", "mock"]
    run_set_id: str | None = None
    cell: str | None = None
    repeat: int = 0
    config_hash: str
    git_sha: str
    created_at: datetime
