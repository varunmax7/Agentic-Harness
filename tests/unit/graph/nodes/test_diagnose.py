from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from roc.domain.ids import new_incident_id, new_run_id, new_thread_id
from roc.domain.run import RunConfig
from roc.graph.deps import build_deps
from roc.graph.nodes.diagnose import diagnose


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
        llm_mode="oracle",
        config_hash="test",
        git_sha="test",
        created_at=datetime.now(UTC),
    )


@pytest.fixture
def deps(tmp_path: Path) -> Any:
    d = build_deps(_run_cfg(), var_dir=tmp_path)
    yield d
    d.close()


def _evidence(evidence_id: str, tool: str, data: dict[str, Any]) -> dict[str, Any]:
    return {
        "evidence_id": evidence_id,
        "tool": tool,
        "args": {},
        "ok": True,
        "summary": f"{tool} -> {data}"[:300],
        "data": data,
        "digest": None,
        "attempts": 1,
        "collected_at_sim": "2026-12-02T00:00:00+05:30",
    }


def _state(deps: Any) -> dict[str, Any]:
    return {
        "alert": deps.scenario.alert.model_dump(mode="json"),
        "status": "DIAGNOSING",
        "evidence": [
            _evidence("E1", "get_job_status", {"status": "FAILED"}),
            _evidence("E2", "check_file_arrival", {"present": True}),
        ],
        "memory_hits": [],
        "job_sheet": [{"node": "gather_evidence", "status": "TRIAGING", "ok": True}],
        "feedback": [],
        "budget": {
            "llm_calls": 0,
            "tool_calls": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "cost_usd": 0.0,
        },
        "prompt_versions": {},
    }


def test_diagnose_returns_the_scenarios_ground_truth_root_cause_in_oracle_mode(deps: Any) -> None:
    out = diagnose(_state(deps), deps)
    assert out["diagnosis"]["root_cause"] == "LATE_INPUT_FILE"
    assert out["diagnosis"]["confidence"] > deps.config.run.diagnosis_min_confidence
    assert "E1" in out["diagnosis"]["evidence_refs"] or "E2" in out["diagnosis"]["evidence_refs"]


def test_diagnose_tracks_llm_budget_and_prompt_version(deps: Any) -> None:
    out = diagnose(_state(deps), deps)
    assert out["budget"]["llm_calls"] == 1
    assert out["budget"]["tokens_in"] >= 0
    assert out["prompt_versions"]["diagnose"] == "v1"


def test_diagnose_accumulates_budget_on_top_of_prior_usage(deps: Any) -> None:
    state = _state(deps)
    state["budget"] = {
        "llm_calls": 2,
        "tool_calls": 5,
        "tokens_in": 100,
        "tokens_out": 50,
        "cost_usd": 0.01,
    }
    out = diagnose(state, deps)
    assert out["budget"]["llm_calls"] == 3
    assert out["budget"]["tool_calls"] == 5  # diagnose doesn't call tools, left untouched
