from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from roc.config import BudgetsSpec
from roc.domain.enums import IncidentStatus
from roc.domain.ids import new_incident_id, new_run_id, new_thread_id
from roc.domain.plan import PlanStep
from roc.domain.run import RunConfig
from roc.graph.deps import Budget, _RunbookGuard, build_deps, job_sheet_entry, make_node
from roc.graph.state import IncidentState, InvalidTransition
from roc.harness.context import RunCtx
from roc.harness.errors import BudgetExceeded, HarnessError, RunbookViolation
from roc.knowledge.runbooks import load_all_runbooks


def _run_cfg(scenario_id: str = "S01") -> RunConfig:
    run_id = new_run_id()
    incident_id = new_incident_id(date(2026, 12, 2), scenario_id, run_id)
    return RunConfig(
        run_id=run_id,
        thread_id=new_thread_id(incident_id),
        incident_id=incident_id,
        scenario_id=scenario_id,
        fault_profile="none",
        healing=True,
        prompt_set="v1",
        approver="auto",
        seed=1,
        llm_mode="mock",
        config_hash="test",
        git_sha="test",
        created_at=datetime.now(UTC),
    )


@pytest.fixture
def deps(tmp_path: Path) -> Any:
    d = build_deps(_run_cfg(), var_dir=tmp_path)
    yield d
    d.close()


def test_build_deps_wires_a_working_executor(deps: Any) -> None:
    ctx = RunCtx(
        run_id=deps.run_cfg.run_id,
        thread_id=deps.run_cfg.thread_id,
        incident_id=deps.run_cfg.incident_id,
        plan_id="",
        approval_id="",
        runbook_id="",
    )
    result = deps.executor.call_read(
        "get_job_status", {"job_id": "settlement_batch", "business_date": "2026-12-02"}, ctx
    )
    assert result["status"] in {"SUCCESS", "FAILED", "RUNNING", "NOT_RUN"}


def test_build_deps_clock_matches_world_clock(deps: Any) -> None:
    assert deps.clock is deps.world.clock


def test_build_deps_loads_runbooks_and_config(deps: Any) -> None:
    assert "RB-01" in deps.runbooks
    assert deps.config.run.max_plan_attempts >= 1


# ------------------------------------------------------------------------------------- Budget


def _budgets(**overrides: Any) -> BudgetsSpec:
    base = {"max_llm_calls": 2, "max_tool_calls": 3, "max_wall_s": 600}
    base.update(overrides)
    return BudgetsSpec.model_validate(base)


def test_budget_ok_under_limits() -> None:
    budget = Budget(limits=_budgets())
    budget.check({"budget": {"llm_calls": 1, "tool_calls": 1}})


def test_budget_raises_over_llm_calls() -> None:
    budget = Budget(limits=_budgets())
    with pytest.raises(BudgetExceeded):
        budget.check({"budget": {"llm_calls": 3, "tool_calls": 0}})


def test_budget_raises_over_tool_calls() -> None:
    budget = Budget(limits=_budgets())
    with pytest.raises(BudgetExceeded):
        budget.check({"budget": {"llm_calls": 0, "tool_calls": 4}})


def test_budget_raises_over_wall_time() -> None:
    budget = Budget(limits=_budgets(max_wall_s=0))
    with pytest.raises(BudgetExceeded):
        budget.check({"budget": {}})


def test_budget_tolerates_missing_budget_key() -> None:
    Budget(limits=_budgets()).check({})


# -------------------------------------------------------------------------------- node wrapper


class _NoHealingEvents:
    """Stands in for `ToolExecutor`/`LLMGateway` -- just enough for the P8 drain in
    `make_node`'s wrapper to have something to call."""

    def drain_healing_events(self) -> list[dict[str, Any]]:
        return []


@dataclass
class _FakeDeps:
    budget: Budget
    clock: Any
    executor: Any = field(default_factory=_NoHealingEvents)
    llm: Any = field(default_factory=_NoHealingEvents)


class _FakeClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)


def _fake_deps(**budget_overrides: Any) -> _FakeDeps:
    return _FakeDeps(budget=Budget(limits=_budgets(**budget_overrides)), clock=_FakeClock())


def test_node_wrapper_runs_fn_and_advances_status() -> None:
    node = make_node(_fake_deps())

    @node("intake", IncidentStatus.TRIAGING)
    def intake(state: IncidentState, deps: Any) -> dict[str, Any]:
        return {"evidence": []}

    out = intake({"status": IncidentStatus.OPEN.value, "budget": {}})
    assert out["status"] == IncidentStatus.TRIAGING.value
    assert out["last_error"] is None
    assert out["job_sheet"][0]["node"] == "intake"
    assert out["job_sheet"][0]["ok"] is True


def test_node_wrapper_rejects_illegal_transition() -> None:
    node = make_node(_fake_deps())

    @node("execute", IncidentStatus.EXECUTING)
    def execute(state: IncidentState, deps: Any) -> dict[str, Any]:
        return {}

    with pytest.raises(InvalidTransition):
        execute({"status": IncidentStatus.OPEN.value, "budget": {}})


def test_node_wrapper_turns_harness_error_into_last_error() -> None:
    node = make_node(_fake_deps())

    @node("diagnose", IncidentStatus.DIAGNOSING)
    def diagnose(state: IncidentState, deps: Any) -> dict[str, Any]:
        raise HarnessError("boom")

    out = diagnose({"status": IncidentStatus.TRIAGING.value, "budget": {}})
    assert out["last_error"] == {
        "node": "diagnose",
        "kind": "HarnessError",
        "reason": "HarnessError",
        "message": "boom",
    }
    assert out["status"] == IncidentStatus.DIAGNOSING.value
    assert out["job_sheet"][0]["ok"] is False


def test_node_wrapper_budget_exceeded_becomes_last_error() -> None:
    node = make_node(_fake_deps(max_tool_calls=0))

    @node("gather_evidence", IncidentStatus.TRIAGING)
    def gather_evidence(state: IncidentState, deps: Any) -> dict[str, Any]:
        raise AssertionError("fn must not run once the budget check fails")

    out = gather_evidence({"status": IncidentStatus.TRIAGING.value, "budget": {"tool_calls": 1}})
    assert out["last_error"]["kind"] == "BudgetExceeded"


def test_node_wrapper_records_status_and_budget_on_the_node_span(tmp_path: Path) -> None:
    """§9.12.2's `node.<name>` row: `roc.node`, `roc.status` and the budget counters — and the
    error kind when the node turned a `HarnessError` into `last_error`."""
    import json

    from roc.harness import telemetry
    from roc.settings import RocSettings

    telemetry.init_tracing(RocSettings(var_dir=tmp_path, tracing="jsonl"))
    node = make_node(_fake_deps())

    @node("diagnose", IncidentStatus.DIAGNOSING)
    def diagnose(state: IncidentState, deps: Any) -> dict[str, Any]:
        return {"budget": {"llm_calls": 1, "tool_calls": 3}}

    @node("plan", IncidentStatus.PLANNING)
    def plan(state: IncidentState, deps: Any) -> dict[str, Any]:
        raise HarnessError("boom")

    run_cfg = _run_cfg()
    with telemetry.run_span(run_cfg):
        diagnose({"status": IncidentStatus.TRIAGING.value, "budget": {}})
        plan({"status": IncidentStatus.DIAGNOSING.value, "budget": {"tool_calls": 2}})
    telemetry.flush()

    lines = (tmp_path / "traces" / f"{run_cfg.run_id}.jsonl").read_text().splitlines()
    spans = {
        s["name"]: s["attributes"] for s in (json.loads(line) for line in lines if line.strip())
    }
    assert spans["node.diagnose"]["roc.node"] == "diagnose"
    assert spans["node.diagnose"]["roc.status"] == IncidentStatus.DIAGNOSING.value
    assert spans["node.diagnose"]["roc.budget.llm_calls"] == 1
    assert spans["node.diagnose"]["roc.budget.tool_calls"] == 3
    assert "roc.error.kind" not in spans["node.diagnose"]
    # The failing node reports no budget of its own, so the counters fall back to the state it
    # was handed — the node span should never claim a run used fewer calls than it had.
    assert spans["node.plan"]["roc.budget.tool_calls"] == 2
    assert spans["node.plan"]["roc.error.kind"] == "HarnessError"


def test_node_wrapper_lets_graph_interrupt_propagate() -> None:
    class FakeGraphInterrupt(Exception):
        pass

    node = make_node(_fake_deps())

    @node("approval_gate", IncidentStatus.AWAITING_APPROVAL)
    def approval_gate(state: IncidentState, deps: Any) -> dict[str, Any]:
        raise FakeGraphInterrupt("paused for approval")

    with pytest.raises(FakeGraphInterrupt):
        approval_gate({"status": IncidentStatus.PLANNING.value, "budget": {}})


def test_job_sheet_entry_shape() -> None:
    entry = job_sheet_entry("plan", {"status": "PLANNING"}, _FakeClock())
    assert entry["node"] == "plan"
    assert entry["status"] == "PLANNING"
    assert entry["ok"] is True
    assert "sim_ts" in entry


# ------------------------------------------------------------------------------ RunbookGuard

_HOST_EVIDENCE = [
    {
        "tool": "query_metrics",
        "ok": True,
        "args": {"target": "hostA"},
        "data": {"metric": "disk_used_pct", "latest": 95},
    }
]


def test_runbook_guard_rejects_a_tool_not_in_the_runbook() -> None:
    guard = _RunbookGuard(load_all_runbooks())
    step = PlanStep(index=0, kind="action", tool="restart_service", args={}, rationale="x")
    with pytest.raises(RunbookViolation):
        guard.assert_step_allowed("RB-01", step, {})


def test_runbook_guard_allows_a_step_matching_its_runbook() -> None:
    guard = _RunbookGuard(load_all_runbooks())
    step = PlanStep(
        index=0,
        kind="action",
        tool="purge_temp_files",
        args={"host": "hostA", "path": "/batch/tmp"},
        rationale="x",
    )
    guard.assert_step_allowed("RB-01", step, {"evidence": _HOST_EVIDENCE})


def test_runbook_guard_rejects_an_arg_that_violates_a_constraint() -> None:
    guard = _RunbookGuard(load_all_runbooks())
    step = PlanStep(
        index=0,
        kind="action",
        tool="purge_temp_files",
        args={"host": "hostA", "path": "/etc"},
        rationale="x",
    )
    with pytest.raises(RunbookViolation):
        guard.assert_step_allowed("RB-01", step, {"evidence": _HOST_EVIDENCE})


def test_runbook_guard_rejects_a_step_missing_a_constrained_arg() -> None:
    guard = _RunbookGuard(load_all_runbooks())
    step = PlanStep(
        index=0,
        kind="action",
        tool="purge_temp_files",
        args={"host": "hostA"},  # "path" is constrained by RB-01 but omitted here
        rationale="x",
    )
    with pytest.raises(RunbookViolation, match="missing required arg 'path'"):
        guard.assert_step_allowed("RB-01", step, {"evidence": _HOST_EVIDENCE})


def test_runbook_guard_aligns_by_plan_position_not_tool_name() -> None:
    """Regression: RB-04 has two `rerun_job` actions with different arg constraints.

    Matching on tool name alone checked the second step against the first step's constraints
    and blocked a correct plan (it cost S05 and S16 their resolution). The guard must align
    the plan to the runbook the same way `match_plan` does.
    """
    runbooks = load_all_runbooks()
    guard = _RunbookGuard(runbooks)
    rb04 = runbooks["RB-04"]
    assert [s.tool for s in rb04.steps] == ["rerun_job", "rerun_job"], "RB-04 shape changed"

    upstream = PlanStep(
        index=0,
        kind="action",
        tool="rerun_job",
        args={"job_id": "exchange_file_ingest_bse", "business_date": "2026-12-02"},
        rationale="rerun the failed upstream job",
    )
    downstream = PlanStep(
        index=1,
        kind="action",
        tool="rerun_job",
        args={"job_id": "trade_enrichment", "business_date": "2026-12-02"},
        rationale="rerun the alerting job",
    )
    state = {
        "alert": {"job_id": "trade_enrichment", "business_date": "2026-12-02"},
        "diagnosis": {"affected": {"job_id": "exchange_file_ingest_bse"}},
        "evidence": [],
        "plan": {"steps": [upstream.model_dump(mode="json"), downstream.model_dump(mode="json")]},
    }

    guard.assert_step_allowed("RB-04", upstream, state)
    guard.assert_step_allowed("RB-04", downstream, state)


def test_runbook_guard_refuses_an_ambiguous_tool_with_no_plan_in_context() -> None:
    guard = _RunbookGuard(load_all_runbooks())
    step = PlanStep(
        index=0,
        kind="action",
        tool="rerun_job",
        args={"job_id": "trade_enrichment", "business_date": "2026-12-02"},
        rationale="x",
    )
    with pytest.raises(RunbookViolation, match="no plan is in context"):
        guard.assert_step_allowed("RB-04", step, {})


def test_runbook_guard_rejects_a_step_that_is_not_in_the_validated_plan() -> None:
    guard = _RunbookGuard(load_all_runbooks())
    step = PlanStep(
        index=7,
        kind="action",
        tool="rerun_job",
        args={"job_id": "settlement_batch", "business_date": "2026-12-02"},
        rationale="x",
    )
    state = {
        "alert": {"job_id": "settlement_batch", "business_date": "2026-12-02"},
        "plan": {
            "steps": [
                {
                    "index": 0,
                    "kind": "check",
                    "tool": "check_file_arrival",
                    "args": {},
                    "rationale": "x",
                },
                {
                    "index": 1,
                    "kind": "action",
                    "tool": "rerun_job",
                    "args": {},
                    "rationale": "x",
                },
            ]
        },
    }
    with pytest.raises(RunbookViolation, match="not part of the validated plan"):
        guard.assert_step_allowed("RB-07", step, state)


def test_runbook_guard_rejects_an_unknown_runbook_id() -> None:
    guard = _RunbookGuard(load_all_runbooks())
    step = PlanStep(index=0, kind="action", tool="rerun_job", args={}, rationale="x")
    with pytest.raises(RunbookViolation, match="unknown runbook"):
        guard.assert_step_allowed("RB-99", step, {})
