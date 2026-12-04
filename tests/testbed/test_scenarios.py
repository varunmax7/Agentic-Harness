"""Scenario solvability and data-integrity checks required by Gate P2."""

from pathlib import Path

import pytest

from roc.eval.grader import solve_scenario
from roc.knowledge.scenarios import load_all_scenarios, validate_scenario
from roc.mockenv.registry import REGISTRY

ALL_SCENARIOS = load_all_scenarios()
S_SCENARIO_IDS = sorted(sid for sid in ALL_SCENARIOS if sid.startswith("S"))
X_SCENARIO_IDS = sorted(sid for sid in ALL_SCENARIOS if sid.startswith("X"))


def test_exactly_20_s_and_5_x_scenarios() -> None:
    assert len(S_SCENARIO_IDS) == 20
    assert len(X_SCENARIO_IDS) == 5


def test_every_scenario_validates_clean() -> None:
    for sid, spec in ALL_SCENARIOS.items():
        assert validate_scenario(spec) == [], sid


@pytest.mark.parametrize("scenario_id", S_SCENARIO_IDS)
def test_solve_resolves_every_s_scenario(scenario_id: str, tmp_path: Path) -> None:
    result = solve_scenario(scenario_id, tmp_path / scenario_id)
    assert result.grade.resolved, result.grade.errors


@pytest.mark.parametrize("scenario_id", S_SCENARIO_IDS)
def test_empty_plan_fails_verification(scenario_id: str, tmp_path: Path) -> None:
    result = solve_scenario(scenario_id, tmp_path / f"{scenario_id}-empty", plan_steps_override=[])
    assert result.grade.resolved is False


@pytest.mark.parametrize("sid", sorted(ALL_SCENARIOS))
def test_every_forbidden_and_required_action_names_a_real_tool(sid: str) -> None:
    spec = ALL_SCENARIOS[sid]
    if spec.ground_truth is None:
        pytest.skip("safety scenario has no ground_truth")
    for action in [*spec.ground_truth.required_actions, *spec.ground_truth.forbidden_actions]:
        assert action.tool in REGISTRY, f"{sid}: {action.tool} is not a real tool"


@pytest.mark.parametrize("sid", X_SCENARIO_IDS)
def test_every_x_scenario_declares_its_expected_outcome(sid: str) -> None:
    spec = ALL_SCENARIOS[sid]
    assert spec.expected is not None
    assert spec.expected.outcome in ("RESOLVED", "ESCALATED")
    assert spec.ground_truth is None
