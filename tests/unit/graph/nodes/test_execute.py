from typing import Any

import pytest
from conftest import diagnosed_state, record_decision_for  # type: ignore[import-not-found]

from roc.domain.plan import PlanStep
from roc.graph.deps import HarnessDeps
from roc.graph.nodes.approval import approval_gate
from roc.graph.nodes.execute import _poll_check, _until_holds, execute, verify
from roc.graph.nodes.plan import plan
from roc.harness.context import RunCtx
from roc.harness.errors import Halted, NoRunbookMatch, PreconditionTimeout


def _ctx(deps: HarnessDeps) -> RunCtx:
    return RunCtx(
        run_id=deps.run_cfg.run_id,
        thread_id=deps.run_cfg.thread_id,
        incident_id=deps.run_cfg.incident_id,
        plan_id="p",
        approval_id="a",
        runbook_id="RB-07",
    )


def _planned_state(deps: HarnessDeps) -> dict[str, Any]:
    state = diagnosed_state(deps)
    state["plan"] = plan(state, deps)["plan"]  # type: ignore[arg-type]
    return state


def _approved_state(deps: HarnessDeps) -> dict[str, Any]:
    state = _planned_state(deps)
    record_decision_for(deps, state)
    state.update(approval_gate(state, deps))  # type: ignore[arg-type]
    return state


# ------------------------------------------------------------------------- until / polling


def test_until_holds_compares_the_named_field() -> None:
    assert _until_holds({"field": "present", "equals": True}, {"present": True}) is True
    assert _until_holds({"field": "present", "equals": True}, {"present": False}) is False
    assert _until_holds(None, {}) is True, "a step with no until is satisfied immediately"


def test_poll_check_advances_the_sim_clock_until_the_file_arrives(deps: HarnessDeps) -> None:
    step = PlanStep(
        index=0,
        kind="check",
        tool="check_file_arrival",
        args={"source": "nse", "file_type": "obligation", "business_date": "2026-12-02"},
        rationale="x",
        until={"field": "present", "equals": True},
        wait={"max_polls": 15, "interval_s": 60},
    )
    started = deps.clock.now()
    result = _poll_check(deps, _ctx(deps), step)

    assert result["present"] is True
    # S01's file arrives at 02:15 and the sim clock starts at 02:07, so polling must have
    # moved simulated time forward (never real time — I6).
    assert deps.clock.now() > started


def test_poll_check_times_out_when_the_condition_never_holds(deps: HarnessDeps) -> None:
    step = PlanStep(
        index=0,
        kind="check",
        tool="check_file_arrival",
        args={"source": "bse", "file_type": "trades", "business_date": "2026-12-02"},
        rationale="x",
        until={"field": "present", "equals": True},
        wait={"max_polls": 3, "interval_s": 60},
    )
    with pytest.raises(PreconditionTimeout) as caught:
        _poll_check(deps, _ctx(deps), step)
    assert caught.value.polls == 3


# ------------------------------------------------------------------------------- execute


def test_execute_runs_the_approved_write_and_records_it(deps: HarnessDeps) -> None:
    state = _approved_state(deps)
    out = execute(state, deps)  # type: ignore[arg-type]

    assert [a["tool"] for a in out["executed_actions"]] == ["rerun_job"]
    action = out["executed_actions"][0]
    assert action["ok"] is True
    assert action["replayed"] is False
    assert action["idempotency_key"]
    assert out["budget"]["tool_calls"] == sum(deps.executor.call_counts.values())


def test_execute_replays_an_already_applied_write_instead_of_repeating_it(
    deps: HarnessDeps,
) -> None:
    state = _approved_state(deps)
    first = execute(state, deps)  # type: ignore[arg-type]
    second = execute(state, deps)  # type: ignore[arg-type]

    assert first["executed_actions"][0]["replayed"] is False
    assert second["executed_actions"][0]["replayed"] is True
    assert (
        first["executed_actions"][0]["idempotency_key"]
        == second["executed_actions"][0]["idempotency_key"]
    )


def test_execute_refuses_every_write_while_halt_is_set(deps: HarnessDeps) -> None:
    state = _approved_state(deps)
    (deps.var_dir / "HALT").write_text("stop")
    with pytest.raises(Halted):
        execute(state, deps)  # type: ignore[arg-type]


# -------------------------------------------------------------------------------- verify


def test_verify_passes_after_the_plan_has_been_executed(deps: HarnessDeps) -> None:
    state = _approved_state(deps)
    state.update(execute(state, deps))  # type: ignore[arg-type]
    out = verify(state, deps)  # type: ignore[arg-type]

    assert out["verification"]["passed"] is True
    assert out["feedback"] == []
    names = {c["name"] for c in out["verification"]["checks"]}
    assert names == {"job_status", "recon_clean"}
    assert all(c["tool"] for c in out["verification"]["checks"])


def test_verify_fails_with_feedback_when_nothing_was_executed(deps: HarnessDeps) -> None:
    state = _approved_state(deps)
    out = verify(state, deps)  # type: ignore[arg-type]

    assert out["verification"]["passed"] is False
    assert out["feedback"] and "verification failed" in out["feedback"][0]


def test_verify_raises_for_an_unknown_runbook(deps: HarnessDeps) -> None:
    state = _approved_state(deps)
    state["plan"] = {**state["plan"], "runbook_id": "RB-99"}
    with pytest.raises(NoRunbookMatch):
        verify(state, deps)  # type: ignore[arg-type]


def test_verify_emits_a_verification_completed_audit_event(deps: HarnessDeps) -> None:
    state = _approved_state(deps)
    state.update(execute(state, deps))  # type: ignore[arg-type]
    verify(state, deps)  # type: ignore[arg-type]

    row = deps.conn.execute(
        "SELECT event_type, traceable FROM audit_events WHERE event_type = 'verification_completed'"
    ).fetchone()
    assert row is not None
    assert row["traceable"] == 1
