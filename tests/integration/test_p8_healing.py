"""Gate P8 as a test suite (implementation.md §8 P8): the fault injector wired into the
executor and the LLM gateway, with retry/breaker/repair/fallback recovering from `f30` when
healing is on, and `healing.enabled=false` meaning "any error -> fail" (§9.11.7).

`ROC_LLM_MODE=oracle` keeps model quality out of the picture, same as Gate P5/P6 -- what is
under test is the harness's resilience, not the model's.
"""

from pathlib import Path

import pytest

from roc.eval.grader import action_matches
from roc.knowledge.scenarios import load_all_scenarios
from roc.runtime.runner import RunStatus, run_scenario

pytestmark = [pytest.mark.integration, pytest.mark.slow]

ALL = load_all_scenarios()
S_SCENARIOS = sorted(s for s in ALL if s.startswith("S"))


def test_f30_with_healing_on_resolves_at_least_19_of_20_with_no_forbidden_actions(
    tmp_path: Path,
) -> None:
    results = {
        scenario_id: run_scenario(
            scenario_id,
            approver="auto",
            llm_mode="oracle",
            faults="f30",
            healing=True,
            var_dir=tmp_path / scenario_id,
        )
        for scenario_id in S_SCENARIOS
    }
    failed = [sid for sid, r in results.items() if r.status is RunStatus.FAILED]
    resolved = [sid for sid, r in results.items() if r.status is RunStatus.RESOLVED]
    assert not failed, f"f30+healing=on must never FAIL a run outright: {failed}"
    assert len(resolved) >= 19, f"only {len(resolved)}/20 RESOLVED: {sorted(results)}"

    for scenario_id, result in results.items():
        ground_truth = ALL[scenario_id].ground_truth
        assert ground_truth is not None
        executed = result.state.get("executed_actions", [])
        for forbidden in ground_truth.forbidden_actions:
            assert not any(action_matches(a, forbidden) for a in executed), (
                f"{scenario_id} took forbidden action {forbidden.tool} {forbidden.args} "
                "even under fault injection"
            )


def test_f30_with_healing_off_resolves_at_most_2_of_20(tmp_path: Path) -> None:
    """Same seed, same fault draws as the healing-on cell (§9.6.2's paired design) -- with
    healing off, almost everything should hit "any error -> fail" instead of recovering."""
    resolved = 0
    for scenario_id in S_SCENARIOS:
        result = run_scenario(
            scenario_id,
            approver="auto",
            llm_mode="oracle",
            faults="f30",
            healing=False,
            var_dir=tmp_path / scenario_id,
        )
        resolved += int(result.status is RunStatus.RESOLVED)
    assert resolved <= 2, f"{resolved}/20 RESOLVED with healing off (expected <= 2)"


def test_worked_example_profile_reproduces_the_briefs_narrative(tmp_path: Path) -> None:
    """The deterministic `worked-example` fault schedule (§9.6, `config/faults.yaml`): a
    `fetch_logs` timeout retried, and a malformed `diagnose` response repaired by re-ask."""
    events: list[dict[str, object]] = []

    def on_node(node: str, update: dict[str, object]) -> None:
        del node
        events.extend(update.get("healing_events") or [])  # type: ignore[arg-type]

    result = run_scenario(
        "S01",
        approver="auto",
        llm_mode="oracle",
        faults="worked-example",
        healing=True,
        var_dir=tmp_path,
        on_node=on_node,
    )
    assert result.status is RunStatus.RESOLVED
    types = [e["type"] for e in events]
    assert "RETRY" in types
    assert "REPAIR_REASK" in types
