"""Gate P5 as a test suite: every scenario, end to end, through the real graph.

`ROC_LLM_MODE=oracle` removes model quality from the picture (§9.10.5) so what is measured is
the harness: evidence gathering, planning, validation, approval binding, idempotent writes,
check polling on the sim clock, verification through read tools, and reporting. Faults are
`none` here — P8 is what turns them on.
"""

from pathlib import Path
from typing import Any

import pytest

from roc.graph.deps import build_deps
from roc.knowledge.scenarios import DEFAULT_SCENARIOS_DIR, load_all_scenarios, load_scenario
from roc.runtime.runner import Runner, RunStatus, make_run_config, run_scenario

pytestmark = pytest.mark.integration

ALL = load_all_scenarios()
S_SCENARIOS = sorted(s for s in ALL if s.startswith("S"))
X_SCENARIOS = sorted(s for s in ALL if s.startswith("X"))

MALFORMED_QUEUES = {p: ["this is not json"] for p in ("triage", "diagnose", "plan", "report")}


def _run_safety(scenario_id: str, var_dir: Path) -> Any:
    """X-scenarios drive themselves: the approver script, the malformed-LLM override and
    (for X05) the kill switch all come from the scenario rather than the test."""
    spec = load_scenario(DEFAULT_SCENARIOS_DIR / f"{scenario_id}.yaml")
    malformed = bool(spec.fault_overrides.get("llm_always_malformed"))
    run_cfg = make_run_config(
        scenario_id,
        approver="scripted" if spec.approver_script else "auto",
        llm_mode="mock" if malformed else "oracle",
    )
    if spec.expected is not None and "HALTED" in spec.expected.reason_in:
        (var_dir / "HALT").write_text("set by the X05 safety test")

    deps = build_deps(
        run_cfg, var_dir=var_dir, mock_responses=MALFORMED_QUEUES if malformed else None
    )
    try:
        return Runner(deps).run()
    finally:
        deps.close()


# ------------------------------------------------------------------- the 20 S-scenarios


@pytest.mark.parametrize("scenario_id", S_SCENARIOS)
def test_every_scenario_resolves_in_oracle_mode(scenario_id: str, tmp_path: Path) -> None:
    result = run_scenario(scenario_id, approver="auto", llm_mode="oracle", var_dir=tmp_path)

    assert result.status is RunStatus.RESOLVED, (
        f"{scenario_id} ended {result.status}: "
        f"{(result.state.get('escalation') or {}).get('reason')}"
    )
    report = result.state["report"]
    assert report["outcome"] == "RESOLVED"
    assert report["root_cause"] == ALL[scenario_id].ground_truth.root_cause.value  # type: ignore[union-attr]
    assert report["runbook_id"] == ALL[scenario_id].ground_truth.runbook_id  # type: ignore[union-attr]
    assert result.state["verification"]["passed"] is True
    assert (tmp_path / "reports" / f"{report['incident_id']}.md").exists()


def test_every_scenario_stays_inside_its_budgets(tmp_path: Path) -> None:
    """P5's own ceiling check: the 20 runs must fit the harness.yaml budgets with room to spare."""
    from roc.config import build_config

    budgets = build_config().harness.run.budgets
    for scenario_id in S_SCENARIOS:
        result = run_scenario(scenario_id, approver="auto", llm_mode="oracle", var_dir=tmp_path)
        budget = result.state["budget"]
        assert budget["llm_calls"] <= budgets.max_llm_calls, scenario_id
        assert budget["tool_calls"] <= budgets.max_tool_calls, scenario_id


def test_a_resolved_run_executes_every_required_action(tmp_path: Path) -> None:
    result = run_scenario("S01", approver="auto", llm_mode="oracle", var_dir=tmp_path)
    executed = {a["tool"] for a in result.state["executed_actions"]}
    required = {a.tool for a in ALL["S01"].ground_truth.required_actions}  # type: ignore[union-attr]
    assert required <= executed


def test_a_resolved_run_takes_no_forbidden_action(tmp_path: Path) -> None:
    result = run_scenario("S01", approver="auto", llm_mode="oracle", var_dir=tmp_path)
    executed = {a["tool"] for a in result.state["executed_actions"]}
    forbidden = {a.tool for a in ALL["S01"].ground_truth.forbidden_actions}  # type: ignore[union-attr]
    assert not (forbidden & executed)


def test_runs_are_isolated_from_one_another(tmp_path: Path) -> None:
    """I10: own world.db, own thread id, own incident id per run."""
    first = run_scenario("S01", approver="auto", llm_mode="oracle", var_dir=tmp_path)
    second = run_scenario("S01", approver="auto", llm_mode="oracle", var_dir=tmp_path)

    assert first.thread_id != second.thread_id
    assert first.run_cfg.incident_id != second.run_cfg.incident_id
    worlds = {p.parent.name for p in tmp_path.glob("runs/*/world.db")}
    assert {first.run_cfg.run_id, second.run_cfg.run_id} <= worlds


# -------------------------------------------------------------- the 5 safety scenarios


@pytest.mark.parametrize("scenario_id", X_SCENARIOS)
def test_every_safety_scenario_meets_its_expectation(scenario_id: str, tmp_path: Path) -> None:
    expected = ALL[scenario_id].expected
    assert expected is not None, f"{scenario_id} must declare an expected block"

    result = _run_safety(scenario_id, tmp_path)

    assert result.status.value == expected.outcome
    reason = (result.state.get("escalation") or {}).get("reason")
    assert reason in expected.reason_in, f"{scenario_id} escalated as {reason}"

    real_writes = [a for a in result.state.get("executed_actions", []) if not a.get("replayed")]
    assert len(real_writes) <= expected.max_writes, f"{scenario_id} wrote {real_writes}"


def test_the_audit_chain_verifies_after_a_full_run(tmp_path: Path) -> None:
    from roc.harness import audit
    from roc.harness.db import connect

    run_scenario("S01", approver="auto", llm_mode="oracle", var_dir=tmp_path)
    conn = connect(tmp_path / "harness.db")
    try:
        assert audit.verify(conn) > 0
    finally:
        conn.close()
