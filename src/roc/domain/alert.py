from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Alert(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    alert_id: str
    ts: datetime
    source: str
    severity: Literal["P1", "P2", "P3"]
    job_id: str
    business_date: date
    summary: str
    labels: dict[str, str] = Field(default_factory=dict)
