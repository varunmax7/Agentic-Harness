from pathlib import Path

import pytest

from roc.harness.prompt_fixtures import build_fixture_variables
from roc.harness.prompts import PromptError, list_prompt_files, load_prompt_file, render_prompt
from roc.knowledge.runbooks import load_all_runbooks
from roc.knowledge.scenarios import load_all_scenarios

DEV_SCENARIOS_DIR = Path("data/dev_scenarios")
ALL_SCENARIOS = load_all_scenarios()
S_SCENARIO_IDS = sorted(sid for sid in ALL_SCENARIOS if sid.startswith("S"))
DEV_SCENARIOS = load_all_scenarios(DEV_SCENARIOS_DIR)
DEV_SCENARIO_IDS = sorted(DEV_SCENARIOS)
RUNBOOKS = load_all_runbooks()
PROMPT_IDS = ["triage", "diagnose", "plan", "report"]
V1_PROMPTS = PROMPT_IDS  # kept for backward-compat with the name P4 tests used


def test_exactly_8_prompt_files_registered() -> None:
    expected = sorted((p, v) for p in PROMPT_IDS for v in ("v1", "v2"))
    assert sorted(list_prompt_files()) == expected


def test_prompt_hash_is_stable() -> None:
    pf = load_prompt_file("triage", "v1")
    from roc.harness.prompts import prompt_hash

    assert prompt_hash(pf) == prompt_hash(load_prompt_file("triage", "v1"))


def test_missing_required_input_raises() -> None:
    with pytest.raises(PromptError):
        render_prompt("triage", "v1", {"alert": {}})


def test_unexpected_variable_raises() -> None:
    variables = {
        "alert": {},
        "evidence_digest": "x",
        "read_tool_catalog": "x",
        "taxonomy": "x",
        "unexpected": "nope",
    }
    with pytest.raises(PromptError):
        render_prompt("triage", "v1", variables)


@pytest.mark.parametrize("scenario_id", S_SCENARIO_IDS)
@pytest.mark.parametrize("prompt_id", PROMPT_IDS)
def test_every_v1_prompt_renders_for_every_s_scenario(
    prompt_id: str, scenario_id: str, tmp_path: Path
) -> None:
    spec = ALL_SCENARIOS[scenario_id]
    variables = build_fixture_variables(prompt_id, spec, tmp_path / scenario_id, RUNBOOKS)
    rendered = render_prompt(prompt_id, "v1", variables)
    assert rendered.system
    assert rendered.user
    assert "<untrusted_data>" in rendered.user


@pytest.mark.parametrize("scenario_id", [*S_SCENARIO_IDS, *DEV_SCENARIO_IDS])
@pytest.mark.parametrize("prompt_id", PROMPT_IDS)
def test_every_v2_prompt_renders_for_every_s_and_dev_scenario(
    prompt_id: str, scenario_id: str, tmp_path: Path
) -> None:
    spec = ALL_SCENARIOS.get(scenario_id) or DEV_SCENARIOS[scenario_id]
    variables = build_fixture_variables(prompt_id, spec, tmp_path / scenario_id, RUNBOOKS)
    rendered = render_prompt(prompt_id, "v2", variables)
    assert rendered.system
    assert rendered.user
    assert "<untrusted_data>" in rendered.user


def test_v2_prompt_hash_differs_from_v1() -> None:
    from roc.harness.prompts import prompt_hash

    for prompt_id in PROMPT_IDS:
        v1_hash = prompt_hash(load_prompt_file(prompt_id, "v1"))
        v2_hash = prompt_hash(load_prompt_file(prompt_id, "v2"))
        assert v1_hash != v2_hash
