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


# ---------------------------------------------------------------- §9.12.2 spans (I11)


def _traced_gateway(tmp_path: Path, **kwargs):
    """A gateway with an audit connection, jsonl tracing on, and a run span ready to open."""
    from datetime import UTC, datetime

    from roc.domain.run import RunConfig
    from roc.harness import telemetry
    from roc.harness.context import RunCtx
    from roc.harness.db import connect
    from roc.settings import RocSettings

    conn = connect(tmp_path / "harness.db")
    telemetry.init_tracing(RocSettings(var_dir=tmp_path, tracing="jsonl"))
    run_cfg = RunConfig(
        run_id="run-llm",
        thread_id="thr-1",
        incident_id="INC-1",
        scenario_id="S01",
        fault_profile="none",
        healing=False,
        prompt_set="v1",
        approver="auto",
        seed=1,
        llm_mode="oracle",
        config_hash="test",
        git_sha="test",
        created_at=datetime.now(UTC),
    )
    ctx = RunCtx(
        run_id="run-llm",
        thread_id="thr-1",
        incident_id="INC-1",
        plan_id="INC-1-P1",
        approval_id="APR-INC-1-P1",
        runbook_id="RB-07",
    )
    return LLMGateway(conn=conn, **kwargs), conn, run_cfg, ctx


def _llm_spans(tmp_path: Path) -> list[dict]:
    import json

    from roc.harness import telemetry

    telemetry.flush()
    lines = (tmp_path / "traces" / "run-llm.jsonl").read_text().splitlines()
    return [
        s for s in (json.loads(line) for line in lines if line.strip()) if s["name"] == "llm.call"
    ]


def test_llm_call_span_carries_the_llm_called_event_id(tmp_path: Path) -> None:
    """§9.12.4: `llm_called` is `traceable=1`. P9.2 left `llm.call` without a `roc.event_id`,
    which is what made every run fall short of fully traced."""
    from roc.harness import telemetry

    spec = SCENARIOS["S01"]
    evidence = build_base_evidence(spec, tmp_path / "evidence")
    variables = build_fixture_variables("diagnose", spec, tmp_path / "vars", RUNBOOKS)
    diagnosis = oracle_diagnose(spec, evidence)
    gw, conn, run_cfg, ctx = _traced_gateway(tmp_path, llm_mode="oracle", healing=True)

    with telemetry.run_span(run_cfg):
        gw.structured(
            "diagnose",
            "v1",
            variables,
            Diagnosis,
            oracle_json=diagnosis.model_dump(mode="json"),
            ctx=ctx,
            context_manifest={"total_tokens": 10, "budget_tokens": 100},
        )

    rows = conn.execute(
        "SELECT event_id FROM audit_events WHERE event_type = 'llm_called'"
    ).fetchall()
    spans = _llm_spans(tmp_path)
    assert len(rows) == len(spans) == 1

    attrs = spans[0]["attributes"]
    assert attrs["roc.event_id"] == rows[0]["event_id"]
    assert attrs["roc.prompt.id"] == "diagnose"
    assert attrs["roc.prompt.version"] == "v1"
    assert attrs["roc.prompt.hash"]
    assert attrs["roc.model.requested"] == "primary"
    assert attrs["roc.model.served"] == "oracle-primary"
    assert attrs["roc.repair.steps"] == 0
    assert attrs["roc.fallback"] is False
    assert attrs["roc.cost_usd"] == 0.0
    assert attrs["roc.context.tokens"] == 10
