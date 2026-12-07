"""Dev set D01-D05 (§9.5.5, P9.1): prompt-development scenarios, never counted in any
reported metric. Loadable, structurally valid, and solvable the same way the frozen S-set is
(Gate P2's proof, mirrored here so a bad dev scenario can't silently poison prompt work)."""

from pathlib import Path

import pytest

from roc.eval.grader import solve_scenario
from roc.knowledge.scenarios import load_all_scenarios, validate_scenario

DEV_SCENARIOS_DIR = Path("data/dev_scenarios")
DEV_SCENARIOS = load_all_scenarios(DEV_SCENARIOS_DIR)
DEV_SCENARIO_IDS = sorted(DEV_SCENARIOS)


def test_exactly_5_dev_scenarios() -> None:
    assert DEV_SCENARIO_IDS == ["D01", "D02", "D03", "D04", "D05"]


def test_every_dev_scenario_validates_clean() -> None:
    for sid, spec in DEV_SCENARIOS.items():
        assert validate_scenario(spec) == [], sid


@pytest.mark.parametrize("scenario_id", DEV_SCENARIO_IDS)
def test_solve_resolves_every_dev_scenario(scenario_id: str, tmp_path: Path) -> None:
    result = solve_scenario(scenario_id, tmp_path / scenario_id, scenarios_dir=DEV_SCENARIOS_DIR)
    assert result.grade.resolved, result.grade.errors
