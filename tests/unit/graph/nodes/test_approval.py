from typing import Any

from conftest import diagnosed_state, record_decision_for  # type: ignore[import-not-found]

from roc.graph.deps import HarnessDeps
from roc.graph.nodes.approval import approval_gate
from roc.graph.nodes.plan import plan


def _planned_state(deps: HarnessDeps) -> dict[str, Any]:
    state = diagnosed_state(deps)
    state["plan"] = plan(state, deps)["plan"]  # type: ignore[arg-type]
    return state


def test_approval_gate_uses_a_decision_already_in_the_table(deps: HarnessDeps) -> None:
    """I9: the table is the source of truth, consulted before the node ever pauses."""
    state = _planned_state(deps)
    request = record_decision_for(deps, state, "approved")

    out = approval_gate(state, deps)  # type: ignore[arg-type]

    assert out["approval"]["request"]["approval_id"] == request.approval_id
    assert out["approval"]["decision"]["decision"] == "approved"
    assert out["status"] == "EXECUTING"
    assert out["feedback"] == []


def test_approval_gate_routes_a_rejection_back_to_planning_with_feedback(
    deps: HarnessDeps,
) -> None:
    state = _planned_state(deps)
    record_decision_for(deps, state, "rejected")

    out = approval_gate(state, deps)  # type: ignore[arg-type]

    assert out["approval"]["decision"]["decision"] == "rejected"
    assert out["status"] == "PLANNING"
    assert out["feedback"] and "rejected" in out["feedback"][0]


def test_approval_gate_is_idempotent_before_it_pauses(deps: HarnessDeps) -> None:
    """I4: `ensure_requested` runs on every re-entry, so re-running must not duplicate rows."""
    state = _planned_state(deps)
    record_decision_for(deps, state, "approved")

    approval_gate(state, deps)  # type: ignore[arg-type]
    approval_gate(state, deps)  # type: ignore[arg-type]

    rows = deps.conn.execute(
        "SELECT COUNT(*) AS n FROM approvals WHERE thread_id = ?", (deps.run_cfg.thread_id,)
    ).fetchone()["n"]
    events = deps.conn.execute(
        "SELECT COUNT(*) AS n FROM audit_events WHERE event_type = 'approval_requested'"
    ).fetchone()["n"]
    assert rows == 1
    assert events == 1


def test_approval_request_binds_every_write_action_to_a_hash(deps: HarnessDeps) -> None:
    """I2's other half: the request enumerates the writes, each with its own action hash."""
    state = _planned_state(deps)
    record_decision_for(deps, state, "approved")

    request = approval_gate(state, deps)["approval"]["request"]  # type: ignore[arg-type]
    write_steps = [s for s in state["plan"]["steps"] if s["kind"] == "action"]

    assert len(request["actions"]) == len(write_steps)
    for action in request["actions"]:
        assert len(action["action_hash"]) == 64
        assert action["idempotency_key"].startswith("idem-")
    assert [c["kind"] for c in request["checks"]] == ["check"]
