"""`approval_gate` (implementation.md §9.8.3, node contract table in §9.7.3).

Invariants I4 and I9 live here:

* I9 — the `approvals` table is the source of truth. `get_decision` is consulted *before*
  pausing, so a decision recorded while the run was down (or by `roc approve` in another
  process) is picked up without ever asking again.
* I4 — everything before `interrupt()` is idempotent (`ensure_requested` is an
  `INSERT OR IGNORE` keyed by the deterministic `approval_id`), because LangGraph re-runs the
  whole node on resume. `interrupt()` raises `GraphInterrupt`, which is not a `HarnessError`,
  so the node wrapper never catches it.
"""

from typing import Any

from langgraph.types import interrupt

from roc.domain.approval import ApprovalDecision
from roc.domain.enums import IncidentStatus
from roc.domain.plan import RemediationPlan
from roc.graph.deps import HarnessDeps
from roc.graph.state import IncidentState
from roc.harness.approvals import build_request
from roc.harness.context import RunCtx
from roc.runtime.crash import crash_point


def approval_gate(state: IncidentState, deps: HarnessDeps) -> dict[str, Any]:
    plan = RemediationPlan.model_validate(state["plan"])
    diagnosis = state.get("diagnosis") or {}

    request = build_request(
        {
            **state,
            "diagnosis_summary": diagnosis.get("summary", ""),
            "evidence_refs": diagnosis.get("evidence_refs", []),
        },
        plan,
    )
    ctx = RunCtx(
        run_id=deps.run_cfg.run_id,
        thread_id=deps.run_cfg.thread_id,
        incident_id=deps.run_cfg.incident_id,
        plan_id=plan.plan_id,
        approval_id=request.approval_id,
        runbook_id=plan.runbook_id,
        state=dict(state),
    )

    deps.approvals.ensure_requested(request, ctx)
    crash_point("CR1", thread_id=deps.run_cfg.thread_id, var_dir=deps.var_dir)

    decision = deps.approvals.get_decision(request.approval_id)
    if decision is None:
        raw = interrupt(request.model_dump(mode="json"))
        decision = deps.approvals.record_decision(ApprovalDecision.model_validate(raw), ctx)

    approved = decision.decision == "approved"
    return {
        "approval": {
            "request": request.model_dump(mode="json"),
            "decision": decision.model_dump(mode="json"),
        },
        "status": (IncidentStatus.EXECUTING if approved else IncidentStatus.PLANNING).value,
        "feedback": []
        if approved
        else [f"approver rejected: {decision.comment or '(no comment)'}"],
    }
