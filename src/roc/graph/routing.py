"""Pure routing functions between graph nodes (implementation.md §9.7.4, I14).

Each function takes the current `IncidentState` (and, where a threshold is needed, the
`HarnessConfig`) and returns the name of the next node, or `END`. Every edge in the §9.7.4 table
has a unit test. No side effects, no I/O: these are plain functions of their inputs.
"""

from typing import Final

from langgraph.graph import END

from roc.config import HarnessConfig
from roc.domain.enums import RootCause
from roc.graph.state import IncidentState

ESCALATE: Final = "escalate"
FAIL: Final = "fail"


def _error_route(state: IncidentState, config: HarnessConfig) -> str | None:
    """Both error rules, in the order §9.7.4 lists them, or None when there is no error.

    The table spells the second rule out only on some rows (`gather_evidence`, `diagnose`,
    `plan`), but it has to hold for every node: once `last_error` is set, the fields a router
    would otherwise read (`validation`, `approval`, `executed_actions`, `verification`) may
    still hold the *previous* loop iteration's values, and routing on those would carry a
    failed run forward as if it had succeeded. So this is the first check in every router.
    """
    if state.get("last_error") is None:
        return None
    return FAIL if not config.healing.enabled else ESCALATE


def after_intake(state: IncidentState, config: HarnessConfig) -> str:
    """Not in the §9.7.4 table (intake has no row there); its own node contract is explicit:
    "invalid alert -> fail" — unlike every other node, intake never escalates."""
    del config
    if state.get("last_error") is not None:
        return FAIL
    return "gather_evidence"


def after_gather_evidence(state: IncidentState, config: HarnessConfig) -> str:
    if (route := _error_route(state, config)) is not None:
        return route
    return "recall_memory"


def after_recall_memory(state: IncidentState, config: HarnessConfig) -> str:
    """Also not in the §9.7.4 table — `recall_memory` never raises, so its only error path is
    the universal one the node wrapper can still produce (a failed pre-flight budget check)."""
    if (route := _error_route(state, config)) is not None:
        return route
    return "diagnose"


def after_diagnose(state: IncidentState, config: HarnessConfig) -> str:
    if (route := _error_route(state, config)) is not None:
        return route
    diagnosis = state.get("diagnosis")
    if diagnosis is None:
        return ESCALATE
    root_cause = diagnosis.get("root_cause")
    confidence = diagnosis.get("confidence", 0.0)
    if root_cause == RootCause.UNKNOWN.value or confidence < config.run.diagnosis_min_confidence:
        return ESCALATE
    return "plan"


def after_plan(state: IncidentState, config: HarnessConfig) -> str:
    if (route := _error_route(state, config)) is not None:
        return route
    return "validate_plan"


def after_validate_plan(state: IncidentState, config: HarnessConfig) -> str:
    if (route := _error_route(state, config)) is not None:
        return route
    validation = state.get("validation")
    ok = bool(validation and validation.get("ok"))
    if ok:
        return "approval_gate"
    if state.get("plan_attempt", 0) < config.run.max_plan_attempts:
        return "plan"
    return ESCALATE


def after_approval_gate(state: IncidentState, config: HarnessConfig) -> str:
    if (route := _error_route(state, config)) is not None:
        return route
    approval = state.get("approval") or {}
    decision = approval.get("decision")
    approved = bool(decision and decision.get("decision") == "approved")
    if approved:
        return "execute"
    if state.get("plan_attempt", 0) < config.run.max_plan_attempts:
        return "plan"
    return ESCALATE


def after_execute(state: IncidentState, config: HarnessConfig) -> str:
    if (route := _error_route(state, config)) is not None:
        return route
    executed_actions = state.get("executed_actions") or []
    if executed_actions and all(action.get("ok") for action in executed_actions):
        return "verify"
    return ESCALATE


def after_verify(state: IncidentState, config: HarnessConfig) -> str:
    if (route := _error_route(state, config)) is not None:
        return route
    verification = state.get("verification")
    passed = bool(verification and verification.get("passed"))
    if passed:
        return "write_report"
    if state.get("plan_attempt", 0) < config.run.max_plan_attempts:
        return "gather_evidence"
    return ESCALATE


def after_escalate(state: IncidentState, config: HarnessConfig) -> str:
    del state, config
    return "write_report"


def after_write_report(state: IncidentState, config: HarnessConfig) -> str:
    del state, config
    return END


def after_fail(state: IncidentState, config: HarnessConfig) -> str:
    del state, config
    return END
