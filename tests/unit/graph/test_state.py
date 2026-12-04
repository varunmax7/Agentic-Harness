import json

import pytest

from roc.domain.enums import IncidentStatus
from roc.graph.state import IncidentState, InvalidTransition, assert_transition

FORWARD_CHAIN = [
    (IncidentStatus.OPEN, IncidentStatus.TRIAGING),
    (IncidentStatus.TRIAGING, IncidentStatus.DIAGNOSING),
    (IncidentStatus.DIAGNOSING, IncidentStatus.PLANNING),
    (IncidentStatus.PLANNING, IncidentStatus.AWAITING_APPROVAL),
    (IncidentStatus.AWAITING_APPROVAL, IncidentStatus.EXECUTING),
    (IncidentStatus.EXECUTING, IncidentStatus.VERIFYING),
    (IncidentStatus.VERIFYING, IncidentStatus.REPORTING),
    (IncidentStatus.REPORTING, IncidentStatus.RESOLVED),
]

EXTRA_EDGES = [
    (IncidentStatus.AWAITING_APPROVAL, IncidentStatus.PLANNING),
    (IncidentStatus.VERIFYING, IncidentStatus.TRIAGING),
    (IncidentStatus.REPORTING, IncidentStatus.ESCALATED),
]

NON_TERMINAL = [
    IncidentStatus.OPEN,
    IncidentStatus.TRIAGING,
    IncidentStatus.DIAGNOSING,
    IncidentStatus.PLANNING,
    IncidentStatus.AWAITING_APPROVAL,
    IncidentStatus.EXECUTING,
    IncidentStatus.VERIFYING,
    IncidentStatus.REPORTING,
]


@pytest.mark.parametrize(("current", "target"), FORWARD_CHAIN)
def test_forward_chain_allowed(current: IncidentStatus, target: IncidentStatus) -> None:
    assert_transition(current.value, target)


@pytest.mark.parametrize(("current", "target"), EXTRA_EDGES)
def test_extra_edges_allowed(current: IncidentStatus, target: IncidentStatus) -> None:
    assert_transition(current.value, target)


@pytest.mark.parametrize("status", list(IncidentStatus))
def test_self_transition_allowed(status: IncidentStatus) -> None:
    assert_transition(status.value, status)


@pytest.mark.parametrize("current", NON_TERMINAL)
def test_any_non_terminal_to_reporting(current: IncidentStatus) -> None:
    assert_transition(current.value, IncidentStatus.REPORTING)


@pytest.mark.parametrize("current", NON_TERMINAL)
def test_any_non_terminal_to_failed(current: IncidentStatus) -> None:
    assert_transition(current.value, IncidentStatus.FAILED)


@pytest.mark.parametrize(
    "terminal", [IncidentStatus.RESOLVED, IncidentStatus.ESCALATED, IncidentStatus.FAILED]
)
def test_terminal_cannot_advance(terminal: IncidentStatus) -> None:
    with pytest.raises(InvalidTransition):
        assert_transition(terminal.value, IncidentStatus.TRIAGING)


def test_skipping_a_stage_is_rejected() -> None:
    with pytest.raises(InvalidTransition):
        assert_transition(IncidentStatus.OPEN.value, IncidentStatus.EXECUTING)


def test_going_backward_past_the_verify_loop_is_rejected() -> None:
    with pytest.raises(InvalidTransition):
        assert_transition(IncidentStatus.EXECUTING.value, IncidentStatus.PLANNING)


def test_unknown_current_status_rejected() -> None:
    with pytest.raises(InvalidTransition):
        assert_transition("NOT_A_STATUS", IncidentStatus.TRIAGING)


def test_incident_state_round_trips_through_json() -> None:
    state: IncidentState = {
        "run_id": "run-1",
        "thread_id": "thread-1",
        "incident_id": "INC-1",
        "scenario_id": "S01",
        "alert": {"job_id": "settlement_batch"},
        "status": IncidentStatus.TRIAGING.value,
        "evidence": [{"id": "E1"}],
        "tool_errors": [],
        "hypotheses": ["LATE_INPUT_FILE"],
        "memory_hits": [],
        "diagnosis": None,
        "plan": None,
        "plan_attempt": 0,
        "validation": None,
        "feedback": [],
        "approval": None,
        "executed_actions": [],
        "verification": None,
        "escalation": None,
        "report": None,
        "failure": None,
        "last_error": None,
        "job_sheet": [{"node": "intake"}],
        "healing_events": [],
        "budget": {
            "llm_calls": 0,
            "tool_calls": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "cost_usd": 0.0,
        },
        "prompt_versions": {"triage": "v1"},
    }
    round_tripped = json.loads(json.dumps(state))
    assert round_tripped == state
