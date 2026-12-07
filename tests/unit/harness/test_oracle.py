from pathlib import Path

import pytest

from roc.domain.diagnosis import Diagnosis
from roc.domain.evidence import TriageOutput
from roc.domain.plan import PlanLLMOutput
from roc.domain.report import ReportNarrative
from roc.harness.oracle import oracle_diagnose, oracle_plan, oracle_report, oracle_triage
from roc.harness.prompt_fixtures import build_base_evidence
from roc.knowledge.scenarios import load_all_scenarios

DEV_SCENARIOS_DIR = Path("data/dev_scenarios")
ALL_SCENARIOS = load_all_scenarios()
S_SCENARIO_IDS = sorted(sid for sid in ALL_SCENARIOS if sid.startswith("S"))
DEV_SCENARIOS = load_all_scenarios(DEV_SCENARIOS_DIR)
DEV_SCENARIO_IDS = sorted(DEV_SCENARIOS)


@pytest.mark.parametrize("scenario_id", [*S_SCENARIO_IDS, *DEV_SCENARIO_IDS])
def test_oracle_outputs_validate_for_every_s_and_dev_scenario(
    scenario_id: str, tmp_path: Path
) -> None:
    spec = ALL_SCENARIOS.get(scenario_id) or DEV_SCENARIOS[scenario_id]
    evidence = build_base_evidence(spec, tmp_path / scenario_id)

    triage = oracle_triage(spec)
    assert isinstance(triage, TriageOutput)
    assert spec.ground_truth is not None
    assert spec.ground_truth.root_cause in triage.hypotheses

    diagnosis = oracle_diagnose(spec, evidence)
    assert isinstance(diagnosis, Diagnosis)
    assert diagnosis.root_cause == spec.ground_truth.root_cause
    assert diagnosis.confidence == 0.9

    plan = oracle_plan(spec)
    assert isinstance(plan, PlanLLMOutput)
    assert plan.runbook_id == spec.ground_truth.runbook_id

    report = oracle_report(spec, "RESOLVED")
    assert isinstance(report, ReportNarrative)


def test_oracle_diagnose_without_ground_truth_is_unknown_low_confidence() -> None:
    from roc.domain.enums import RootCause

    spec = ALL_SCENARIOS["X02"]
    diagnosis = oracle_diagnose(spec, [])
    assert diagnosis.root_cause == RootCause.UNKNOWN
    assert diagnosis.confidence < 0.35  # below harness.yaml's diagnosis_min_confidence
