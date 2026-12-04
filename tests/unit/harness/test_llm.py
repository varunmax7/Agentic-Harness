from pathlib import Path

import pytest

from roc.domain.diagnosis import Diagnosis
from roc.harness.llm import LLMError, LLMGateway
from roc.harness.oracle import oracle_diagnose
from roc.harness.prompt_fixtures import build_base_evidence, build_fixture_variables
from roc.knowledge.runbooks import load_all_runbooks
from roc.knowledge.scenarios import load_all_scenarios

RUNBOOKS = load_all_runbooks()
SCENARIOS = load_all_scenarios()

DIAGNOSE_VARS = {
    "alert": {"job_id": "x", "business_date": "2026-12-02"},
    "evidence_digest": "x",
    "memory_hints": "x",
    "job_sheet": "x",
    "taxonomy": "x",
    "feedback": "x",
}


def test_mock_response_through_router_returns_a_parsed_model() -> None:
    gw = LLMGateway(
        llm_mode="mock",
        healing=False,
        mock_responses={
            "diagnose": [
                '{"root_cause": "DISK_FULL", "summary": "s", "evidence_refs": ["E1"], '
                '"affected": {"job_id": "x"}, "confidence": 0.8, "alternatives": []}'
            ]
        },
    )
    result = gw.structured("diagnose", "v1", DIAGNOSE_VARS, Diagnosis)
    assert result.data.root_cause.value == "DISK_FULL"
    assert result.attempts == 1


def test_mock_mode_raises_llm_error_on_non_json() -> None:
    gw = LLMGateway(llm_mode="mock", healing=False, mock_responses={"diagnose": ["not json"]})
    with pytest.raises(LLMError):
        gw.structured("diagnose", "v1", DIAGNOSE_VARS, Diagnosis)


def test_mock_mode_endless_queue_keeps_failing() -> None:
    gw = LLMGateway(llm_mode="mock", healing=False, mock_responses={"diagnose": ["not json"]})
    for _ in range(3):
        with pytest.raises(LLMError):
            gw.structured("diagnose", "v1", DIAGNOSE_VARS, Diagnosis)


def test_oracle_mode_requires_oracle_json() -> None:
    gw = LLMGateway(llm_mode="oracle", healing=True)
    with pytest.raises(LLMError):
        gw.structured("diagnose", "v1", DIAGNOSE_VARS, Diagnosis)


def test_oracle_mode_end_to_end_for_s01(tmp_path: Path) -> None:
    spec = SCENARIOS["S01"]
    evidence = build_base_evidence(spec, tmp_path / "evidence")
    variables = build_fixture_variables("diagnose", spec, tmp_path / "vars", RUNBOOKS)
    diagnosis = oracle_diagnose(spec, evidence)

    gw = LLMGateway(llm_mode="oracle", healing=True)
    result = gw.structured(
        "diagnose", "v1", variables, Diagnosis, oracle_json=diagnosis.model_dump(mode="json")
    )
    assert result.data.root_cause == spec.ground_truth.root_cause  # type: ignore[union-attr]
    assert result.cost_usd == 0.0
    assert result.model_served == "oracle-primary"
