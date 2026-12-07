from typing import Any

import pytest

from conftest import evidence_entry  # type: ignore[import-not-found]
from roc.domain.alert import Alert
from roc.domain.diagnosis import Affected, Diagnosis
from roc.domain.enums import RootCause
from roc.graph.deps import HarnessDeps
from roc.graph.nodes.plan import CANDIDATE_NEAREST, candidate_runbooks, plan, validate_plan
from roc.harness.errors import NoRunbookMatch


def _diagnosis(deps: HarnessDeps) -> dict[str, Any]:
    return Diagnosis(
        root_cause=RootCause.LATE_INPUT_FILE,
        summary="late NSE obligation file",
        evidence_refs=["E1"],
        affected=Affected(job_id="settlement_batch", source="nse", file_type="obligation"),
        confidence=0.9,
    ).model_dump(mode="json")


def _state(deps: HarnessDeps, **overrides: Any) -> dict[str, Any]:
    state = {
        "alert": deps.scenario.alert.model_dump(mode="json"),
        "status": "PLANNING",
        "diagnosis": _diagnosis(deps),
        "evidence": [
            evidence_entry("E1", "get_job_status", {"status": "FAILED"}),
            evidence_entry(
                "E2",
                "check_file_arrival",
                {"present": True, "checksum_ok": True},
                {"source": "nse", "file_type": "obligation", "business_date": "2026-12-02"},
            ),
        ],
        "feedback": [],
        "plan_attempt": 0,
        "budget": {
            "llm_calls": 0,
            "tool_calls": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "cost_usd": 0.0,
        },
        "prompt_versions": {},
    }
    state.update(overrides)
    return state


# -------------------------------------------------------------------- candidate selection


def test_candidate_runbooks_puts_the_matching_root_cause_first(deps: HarnessDeps) -> None:
    diagnosis = Diagnosis.model_validate(_diagnosis(deps))
    alert = Alert.model_validate(deps.scenario.alert.model_dump(mode="json"))
    candidates = candidate_runbooks(deps.runbooks, diagnosis, alert)

    assert candidates[0].root_cause is RootCause.LATE_INPUT_FILE
    assert candidates[0].id == "RB-07"
    assert len(candidates) == 1 + CANDIDATE_NEAREST
    assert len({rb.id for rb in candidates}) == len(candidates)


def test_candidate_runbooks_is_deterministic(deps: HarnessDeps) -> None:
    diagnosis = Diagnosis.model_validate(_diagnosis(deps))
    alert = Alert.model_validate(deps.scenario.alert.model_dump(mode="json"))
    first = [rb.id for rb in candidate_runbooks(deps.runbooks, diagnosis, alert)]
    second = [rb.id for rb in candidate_runbooks(deps.runbooks, diagnosis, alert)]
    assert first == second


def test_plan_raises_when_there_are_no_runbooks_at_all(deps: HarnessDeps) -> None:
    deps.runbooks = {}
    with pytest.raises(NoRunbookMatch):
        plan(_state(deps), deps)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------------- plan


def test_plan_builds_a_runbook_plan_and_numbers_the_attempt(deps: HarnessDeps) -> None:
    out = plan(_state(deps), deps)  # type: ignore[arg-type]

    assert out["plan_attempt"] == 1
    built = out["plan"]
    assert built["runbook_id"] == "RB-07"
    assert built["plan_id"] == f"{deps.run_cfg.incident_id}-P1"
    assert [s["index"] for s in built["steps"]] == list(range(len(built["steps"])))
    assert out["prompt_versions"]["plan"] == "v1"
    assert out["budget"]["llm_calls"] == 1


def test_plan_copies_until_and_wait_onto_check_steps_only(deps: HarnessDeps) -> None:
    built = plan(_state(deps), deps)["plan"]  # type: ignore[arg-type]
    checks = [s for s in built["steps"] if s["kind"] == "check"]
    actions = [s for s in built["steps"] if s["kind"] == "action"]

    assert checks, "RB-07 starts with a check step"
    for step in checks:
        assert step["until"] == {"field": "present", "equals": True}
        assert step["wait"]["max_polls"] >= 1
    for step in actions:
        assert step["until"] is None
        assert step["wait"] is None


def test_plan_increments_an_existing_attempt(deps: HarnessDeps) -> None:
    out = plan(_state(deps, plan_attempt=1), deps)  # type: ignore[arg-type]
    assert out["plan_attempt"] == 2
    assert out["plan"]["plan_id"].endswith("-P2")


# ------------------------------------------------------------------------- validate_plan


def test_validate_plan_accepts_the_oracle_plan(deps: HarnessDeps) -> None:
    state = _state(deps)
    state["plan"] = plan(state, deps)["plan"]  # type: ignore[arg-type]
    out = validate_plan(state, deps)  # type: ignore[arg-type]

    assert out["validation"]["ok"] is True
    assert out["validation"]["errors"] == []
    assert out["feedback"] == []
    assert out["validation"]["write_step_indexes"] == [1]


def test_validate_plan_rejects_an_unknown_runbook(deps: HarnessDeps) -> None:
    state = _state(deps)
    built = plan(state, deps)["plan"]  # type: ignore[arg-type]
    built["runbook_id"] = "RB-99"
    state["plan"] = built

    out = validate_plan(state, deps)  # type: ignore[arg-type]
    assert out["validation"]["ok"] is False
    assert "RB-99" in out["feedback"][0]


def test_validate_plan_rejects_a_tampered_arg_with_feedback(deps: HarnessDeps) -> None:
    state = _state(deps)
    built = plan(state, deps)["plan"]  # type: ignore[arg-type]
    for step in built["steps"]:
        if step["tool"] == "rerun_job":
            step["args"]["job_id"] = "some_other_job"
    state["plan"] = built

    out = validate_plan(state, deps)  # type: ignore[arg-type]
    assert out["validation"]["ok"] is False
    assert out["feedback"]
    assert any("job_id" in message for message in out["feedback"])
