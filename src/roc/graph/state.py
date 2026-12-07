"""Graph state and status machine (implementation.md §9.7.1-9.7.2, I5).

``IncidentState`` is JSON-only (dict/list/str/int/float/bool/None) so it round-trips through
LangGraph's msgpack checkpointer; Pydantic models are only validated at node boundaries, never
stored directly in state.
"""

import operator
from typing import Annotated, Any, TypedDict

from roc.domain.enums import IncidentStatus
from roc.harness.errors import HarnessError

NON_TERMINAL: frozenset[IncidentStatus] = frozenset(
    {
        IncidentStatus.OPEN,
        IncidentStatus.TRIAGING,
        IncidentStatus.DIAGNOSING,
        IncidentStatus.PLANNING,
        IncidentStatus.AWAITING_APPROVAL,
        IncidentStatus.EXECUTING,
        IncidentStatus.VERIFYING,
        IncidentStatus.REPORTING,
    }
)

TERMINAL: frozenset[IncidentStatus] = frozenset(
    {IncidentStatus.RESOLVED, IncidentStatus.ESCALATED, IncidentStatus.FAILED}
)

_FORWARD_CHAIN: tuple[tuple[IncidentStatus, IncidentStatus], ...] = (
    (IncidentStatus.OPEN, IncidentStatus.TRIAGING),
    (IncidentStatus.TRIAGING, IncidentStatus.DIAGNOSING),
    (IncidentStatus.DIAGNOSING, IncidentStatus.PLANNING),
    (IncidentStatus.PLANNING, IncidentStatus.AWAITING_APPROVAL),
    (IncidentStatus.AWAITING_APPROVAL, IncidentStatus.EXECUTING),
    (IncidentStatus.EXECUTING, IncidentStatus.VERIFYING),
    (IncidentStatus.VERIFYING, IncidentStatus.REPORTING),
    (IncidentStatus.REPORTING, IncidentStatus.RESOLVED),
)

_EXTRA_EDGES: tuple[tuple[IncidentStatus, IncidentStatus], ...] = (
    (IncidentStatus.AWAITING_APPROVAL, IncidentStatus.PLANNING),  # rejection
    (IncidentStatus.VERIFYING, IncidentStatus.TRIAGING),  # verify loop
    (IncidentStatus.REPORTING, IncidentStatus.ESCALATED),  # write_report -> ESCALATED
)


def _build_allowed_transitions() -> dict[IncidentStatus, frozenset[IncidentStatus]]:
    edges: dict[IncidentStatus, set[IncidentStatus]] = {
        status: {status} for status in IncidentStatus
    }
    for src, dst in (*_FORWARD_CHAIN, *_EXTRA_EDGES):
        edges[src].add(dst)
    for src in NON_TERMINAL:
        edges[src].add(IncidentStatus.REPORTING)
        edges[src].add(IncidentStatus.FAILED)
    return {status: frozenset(targets) for status, targets in edges.items()}


ALLOWED_TRANSITIONS: dict[IncidentStatus, frozenset[IncidentStatus]] = _build_allowed_transitions()


class InvalidTransition(HarnessError):
    """Raised by `assert_transition` for a status edge not in `ALLOWED_TRANSITIONS`."""

    def __init__(self, current: str, target: IncidentStatus) -> None:
        self.current = current
        self.target = target
        super().__init__(f"illegal status transition: {current!r} -> {target!r}")


def assert_transition(current: str, target: IncidentStatus) -> None:
    """Raise `InvalidTransition` unless `current -> target` is in `ALLOWED_TRANSITIONS`."""
    try:
        current_status = IncidentStatus(current)
    except ValueError as exc:
        raise InvalidTransition(current, target) from exc
    if target not in ALLOWED_TRANSITIONS[current_status]:
        raise InvalidTransition(current, target)


class IncidentState(TypedDict, total=False):
    # identity (set by intake, never changed)
    run_id: str
    thread_id: str
    incident_id: str
    scenario_id: str
    alert: dict[str, Any]  # Alert
    status: str  # IncidentStatus
    # evidence and memory
    evidence: Annotated[list[dict[str, Any]], operator.add]  # Evidence
    tool_errors: Annotated[list[dict[str, Any]], operator.add]  # ToolErrorRecord
    hypotheses: list[str]
    memory_hits: list[dict[str, Any]]  # MemoryHit
    # reasoning
    diagnosis: dict[str, Any] | None  # Diagnosis
    plan: dict[str, Any] | None  # RemediationPlan
    plan_attempt: int
    validation: dict[str, Any] | None  # PlanValidation
    feedback: list[str]  # validator / approver / verifier feedback for the next plan
    # approval and execution
    approval: dict[str, Any] | None  # {"request": ApprovalRequest, "decision": ApprovalDecision}
    executed_actions: Annotated[list[dict[str, Any]], operator.add]
    verification: dict[str, Any] | None
    # outcome
    escalation: dict[str, Any] | None
    report: dict[str, Any] | None
    failure: dict[str, Any] | None
    last_error: dict[str, Any] | None  # {"node", "kind", "reason", "message"}; cleared by each node
    # harness bookkeeping
    job_sheet: Annotated[list[dict[str, Any]], operator.add]  # one entry per completed node
    healing_events: Annotated[list[dict[str, Any]], operator.add]
    budget: dict[str, Any]  # llm_calls, tool_calls, tokens_in, tokens_out, cost_usd
    prompt_versions: dict[str, str]
    # prompt id -> the §9.9.3 context manifest of the last call made with that prompt. Same
    # last-write-wins bookkeeping shape as `prompt_versions`; §9.9.3 requires the manifest to
    # reach the job sheet, and the job sheet is built from what a node returns.
    context_manifests: dict[str, Any]
