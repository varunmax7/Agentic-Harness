from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from roc.domain.ids import new_incident_id, new_run_id, new_thread_id
from roc.domain.run import RunConfig
from roc.graph.deps import build_deps
from roc.graph.nodes.evidence import gather_evidence, memory_query, recall_memory
from roc.harness.errors import RequiredToolUnavailable, ToolResultInvalid
from roc.harness.memory.long_term import LongTermMemory


def _run_cfg(scenario_id: str = "S01", llm_mode: str = "oracle") -> RunConfig:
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
        llm_mode=llm_mode,  # type: ignore[arg-type]
        config_hash="test",
        git_sha="test",
        created_at=datetime.now(UTC),
    )


@pytest.fixture
def deps(tmp_path: Path) -> Any:
    d = build_deps(_run_cfg(), var_dir=tmp_path)
    yield d
    d.close()


def _initial_state(deps: Any) -> dict[str, Any]:
    return {
        "alert": deps.scenario.alert.model_dump(mode="json"),
        "status": "TRIAGING",
        "evidence": [],
        "budget": {
            "llm_calls": 0,
            "tool_calls": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "cost_usd": 0.0,
        },
        "prompt_versions": {},
    }


def test_gather_evidence_runs_the_base_sweep(deps: Any) -> None:
    out = gather_evidence(_initial_state(deps), deps)
    tools_called = {e["tool"] for e in out["evidence"]}
    assert {"get_job_status", "fetch_logs", "get_dependency_status", "get_recent_changes"} <= (
        tools_called
    )
    assert all(e["evidence_id"] for e in out["evidence"])
    # evidence IDs are assigned starting after whatever was already in state
    assert [e["evidence_id"] for e in out["evidence"]] == [
        f"E{i + 1}" for i in range(len(out["evidence"]))
    ]


def _prior_evidence(evidence_id: str) -> dict[str, Any]:
    return {
        "evidence_id": evidence_id,
        "tool": "get_job_status",
        "args": {},
        "ok": True,
        "summary": "prior pass",
        "data": {},
        "digest": None,
        "attempts": 1,
        "collected_at_sim": "2026-12-02T00:00:00+05:30",
    }


def test_gather_evidence_continues_evidence_ids_across_passes(deps: Any) -> None:
    state = _initial_state(deps)
    state["evidence"] = [_prior_evidence("E1"), _prior_evidence("E2")]
    out = gather_evidence(state, deps)
    assert out["evidence"][0]["evidence_id"] == "E3"


def test_gather_evidence_runs_oracle_triage_probe_and_sets_hypotheses(deps: Any) -> None:
    out = gather_evidence(_initial_state(deps), deps)
    assert out["hypotheses"] == ["LATE_INPUT_FILE"]
    assert any(e["tool"] == "check_file_arrival" for e in out["evidence"])
    assert out["budget"]["llm_calls"] == 1
    assert out["prompt_versions"]["triage"] == "v1"


def test_gather_evidence_tracks_tool_call_budget_from_the_executor(deps: Any) -> None:
    out = gather_evidence(_initial_state(deps), deps)
    assert out["budget"]["tool_calls"] == sum(deps.executor.call_counts.values())
    assert out["budget"]["tool_calls"] >= len(out["evidence"])


def test_gather_evidence_raises_when_a_required_tool_is_unavailable(
    deps: Any, monkeypatch: Any
) -> None:
    original_call_read = deps.executor.call_read

    def failing_call_read(tool: str, args: dict[str, Any], ctx: Any, **kwargs: Any) -> Any:
        if tool == "get_job_status":
            raise ToolResultInvalid(tool, "simulated failure for this test")
        return original_call_read(tool, args, ctx, **kwargs)

    monkeypatch.setattr(deps.executor, "call_read", failing_call_read)
    with pytest.raises(RequiredToolUnavailable):
        gather_evidence(_initial_state(deps), deps)


def test_recall_memory_degrades_when_memory_is_unavailable(deps: Any) -> None:
    deps.memory_factory = lambda: (None, False)
    out = recall_memory(_initial_state(deps), deps)
    assert out["memory_hits"] == []
    assert out["healing_events"][0]["type"] == "DEGRADED"
    assert out["healing_events"][0]["target"] == "memory"
    assert out["healing_events"][0]["at_sim"], "a healing event carries the sim time it happened at"


def test_recall_memory_returns_no_hits_without_degrading_on_an_empty_store(deps: Any) -> None:
    # The run's own memory is real (not seeded by `build_deps` for a non-eval run) and empty:
    # no past incidents to recall is not a degraded condition, just an honest "nothing yet".
    out = recall_memory(_initial_state(deps), deps)
    assert out["memory_hits"] == []
    assert "healing_events" not in out


def test_recall_memory_returns_seeded_hits_for_s01(deps: Any) -> None:
    deps.memory.seed()  # type: ignore[union-attr]
    state = gather_evidence(_initial_state(deps), deps)  # real evidence, including log signals
    out = recall_memory({**_initial_state(deps), **state}, deps)
    assert out["memory_hits"], "S01's late-file alert should recall at least one seed incident"
    assert any(hit["root_cause"] == "LATE_INPUT_FILE" for hit in out["memory_hits"])


def test_memory_query_combines_the_alert_summary_and_the_top_error_templates(deps: Any) -> None:
    from roc.domain.alert import Alert

    alert = Alert.model_validate(deps.scenario.alert.model_dump(mode="json"))
    evidence = gather_evidence(_initial_state(deps), deps)["evidence"]
    query = memory_query(alert, evidence)
    assert alert.summary in query


def test_recall_memory_degrades_when_recall_itself_raises(deps: Any, tmp_path: Path) -> None:
    class _BrokenMemory(LongTermMemory):
        def recall(self, *args: Any, **kwargs: Any) -> Any:
            from roc.harness.errors import MemoryUnavailable

            raise MemoryUnavailable("simulated failure")

    real = deps.memory
    assert real is not None
    broken = _BrokenMemory(
        client=real.client,
        collection=real.collection,
        top_k=real.top_k,
        max_distance=real.max_distance,
        conn=real.conn,
    )
    deps.memory_factory = lambda: (broken, False)
    deps._memory_opened = False
    out = recall_memory(_initial_state(deps), deps)
    assert out["memory_hits"] == []
    assert out["healing_events"][0]["type"] == "DEGRADED"
