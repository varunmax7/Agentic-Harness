from pathlib import Path
from typing import Any

import pytest

from conftest import (  # type: ignore[import-not-found]
    diagnosed_state,
    evidence_entry,
    record_decision_for,
    run_cfg_for,
)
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
    """I13: the kill switch stops the write and the node reports it as `last_error` (so
    routing escalates with HALTED) rather than letting the error unwind the node."""
    state = _approved_state(deps)
    (deps.var_dir / "HALT").write_text("stop")

    out = execute(state, deps)  # type: ignore[arg-type]

    assert out["executed_actions"] == []
    assert out["last_error"]["kind"] == Halted.__name__
    assert deps.world.conn.execute("SELECT COUNT(*) AS n FROM side_effects").fetchone()["n"] == 0


def test_execute_keeps_the_writes_that_already_landed_when_a_later_step_fails(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Regression: a mid-plan failure used to unwind the whole node, so a write that had
    already changed the world was missing from `executed_actions` — and therefore from the
    escalation packet and the report, which told a human nothing had been touched.

    S02's RB-01 is the real two-write plan: purge the disk, then rerun the job.
    """
    from roc.domain.diagnosis import Affected, Diagnosis
    from roc.graph.deps import build_deps

    deps = build_deps(run_cfg_for("S02"), var_dir=tmp_path)
    try:
        scenario = deps.scenario
        assert scenario.ground_truth is not None
        state: dict[str, Any] = {
            "alert": scenario.alert.model_dump(mode="json"),
            "status": "PLANNING",
            "incident_id": deps.run_cfg.incident_id,
            "thread_id": deps.run_cfg.thread_id,
            "diagnosis": Diagnosis(
                root_cause=scenario.ground_truth.root_cause,
                summary=scenario.alert.summary,
                evidence_refs=["E1"],
                affected=Affected.model_validate(scenario.oracle.affected),
                confidence=0.9,
            ).model_dump(mode="json"),
            # RB-01 binds `host` to a query_metrics record showing the disk at or above 90%.
            "evidence": [
                evidence_entry(
                    "E1",
                    "query_metrics",
                    {"metric": "disk_used_pct", "latest": 97},
                    {"target": "batch-01"},
                )
            ],
            "feedback": [],
            "plan_attempt": 0,
            "job_sheet": [],
            "executed_actions": [],
            "budget": {},
            "prompt_versions": {},
        }
        state["plan"] = plan(state, deps)["plan"]  # type: ignore[arg-type]
        writes = [s for s in state["plan"]["steps"] if s["kind"] == "action"]
        assert [s["tool"] for s in writes] == ["purge_temp_files", "rerun_job"]

        record_decision_for(deps, state)
        state.update(approval_gate(state, deps))  # type: ignore[arg-type]

        original_execute_write = deps.executor.execute_write
        calls: list[str] = []

        def failing_execute_write(step: Any, ctx: Any) -> Any:
            calls.append(step.tool)
            if len(calls) > 1:
                raise Halted()  # e.g. the kill switch landing mid-plan
            return original_execute_write(step, ctx)

        monkeypatch.setattr(deps.executor, "execute_write", failing_execute_write)
        out = execute(state, deps)  # type: ignore[arg-type]

        assert calls == ["purge_temp_files", "rerun_job"]
        assert [a["tool"] for a in out["executed_actions"]] == ["purge_temp_files"], (
            "the write that landed before the failure is still recorded in state"
        )
        assert out["last_error"]["kind"] == Halted.__name__
        # and it really did change the world, which is why losing it was dangerous
        side_effects = deps.world.conn.execute("SELECT COUNT(*) AS n FROM side_effects").fetchone()[
            "n"
        ]
        assert side_effects == 1
    finally:
        deps.close()


def test_execute_reports_a_precondition_timeout_as_last_error(deps: HarnessDeps) -> None:
    state = _approved_state(deps)
    plan = dict(state["plan"])
    plan["steps"] = [
        {
            "index": 0,
            "kind": "check",
            "tool": "check_file_arrival",
            "args": {"source": "bse", "file_type": "trades", "business_date": "2026-12-02"},
            "rationale": "never arrives",
            "until": {"field": "present", "equals": True},
            "wait": {"max_polls": 2, "interval_s": 60},
        }
    ]
    state["plan"] = plan

    out = execute(state, deps)  # type: ignore[arg-type]

    assert out["executed_actions"] == []
    assert out["last_error"]["kind"] == PreconditionTimeout.__name__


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


def test_verify_check_span_carries_the_verification_completed_event_id(
    deps: HarnessDeps, tmp_path: Path
) -> None:
    """§9.12.2/§9.12.4: the verdict's span is what makes `verification_completed` traceable."""
    import json

    from roc.harness import telemetry
    from roc.settings import RocSettings

    telemetry.init_tracing(RocSettings(var_dir=tmp_path, tracing="jsonl"))
    state = _approved_state(deps)
    state.update(execute(state, deps))  # type: ignore[arg-type]
    with telemetry.run_span(deps.run_cfg):
        out = verify(state, deps)  # type: ignore[arg-type]
    telemetry.flush()

    trace_file = tmp_path / "traces" / f"{deps.run_cfg.run_id}.jsonl"
    spans = [json.loads(line) for line in trace_file.read_text().splitlines() if line.strip()]
    verify_spans = [s for s in spans if s["name"] == "verify.check"]
    row = deps.conn.execute(
        "SELECT event_id FROM audit_events WHERE event_type = 'verification_completed'"
    ).fetchone()

    assert len(verify_spans) == 1
    attrs = verify_spans[0]["attributes"]
    assert attrs["roc.event_id"] == row["event_id"]
    assert attrs["roc.passed"] is out["verification"]["passed"]
    assert attrs["roc.checks"] == len(out["verification"]["checks"])
    assert attrs["roc.runbook_id"] == state["plan"]["runbook_id"]
