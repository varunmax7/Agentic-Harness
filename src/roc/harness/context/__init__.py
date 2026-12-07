"""RunCtx: the lightweight handle passed to executor/approvals calls.

Not graph state — I5 keeps that JSON-only and validated at node boundaries. A node builds
one of these from its (JSON) state and the current plan/approval, and passes it down to
deps. Its field names double as the AuditCtx protocol audit.emit() expects.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RunCtx:
    run_id: str
    thread_id: str
    incident_id: str
    plan_id: str
    approval_id: str
    runbook_id: str
    state: Mapping[str, Any] = field(default_factory=dict)
    trace_id: str | None = None
    span_id: str | None = None
    sim_ts: str | None = None
