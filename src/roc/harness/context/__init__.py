"""Context assembly (§9.9.2-§9.9.3) and `RunCtx`.

`digest.py` turns raw logs and evidence into the compact, citable text a prompt can afford;
`builder.py` fits those sections into a per-prompt token budget and reports what it had to
cut. `RunCtx` below is unrelated to either — it is the run handle the executor and approvals
store need — and lives here because it did before this package existed, so every existing
`from roc.harness.context import RunCtx` keeps working.

RunCtx: the lightweight handle passed to executor/approvals calls.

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
