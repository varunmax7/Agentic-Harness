from collections.abc import Callable

import pytest
import yaml
from langgraph.graph import END

from roc.config import HarnessConfig
from roc.domain.enums import RootCause
from roc.graph import routing
from roc.graph.state import IncidentState


@pytest.fixture
def config() -> HarnessConfig:
    with open("config/harness.yaml") as f:
        raw = yaml.safe_load(f)
    return HarnessConfig.model_validate(raw)


def _state(**overrides: object) -> IncidentState:
    base: IncidentState = {"last_error": None, "plan_attempt": 0}
    base.update(overrides)  # type: ignore[typeddict-item]
    return base


# ---------------------------------------------------------------- universal healing-off rule


@pytest.mark.parametrize(
    "fn",
    [
        routing.after_gather_evidence,
        routing.after_diagnose,
        routing.after_plan,
        routing.after_validate_plan,
        routing.after_approval_gate,
        routing.after_execute,
        routing.after_verify,
    ],
)
def test_unhealed_error_always_routes_to_fail(
    fn: Callable[[IncidentState, HarnessConfig], str], config: HarnessConfig
) -> None:
    config.healing.enabled = False
    state = _state(
        last_error={"node": "x", "kind": "HarnessError", "reason": "boom", "message": "boom"}
    )
    assert fn(state, config) == "fail"


# ---------------------------------------------------------------------------------- intake


def test_after_intake_no_error_goes_to_gather_evidence(config: HarnessConfig) -> None:
    assert routing.after_intake(_state(), config) == "gather_evidence"


def test_after_intake_error_fails_even_with_healing_on(config: HarnessConfig) -> None:
    assert config.healing.enabled is True
    state = _state(
        last_error={"node": "intake", "kind": "InvalidAlert", "reason": "x", "message": "x"}
    )
    assert routing.after_intake(state, config) == "fail"


# ---------------------------------------------------------------------------- gather_evidence


def test_after_gather_evidence_no_error_goes_to_recall_memory(config: HarnessConfig) -> None:
    assert routing.after_gather_evidence(_state(), config) == "recall_memory"


def test_after_gather_evidence_error_with_healing_escalates(config: HarnessConfig) -> None:
    state = _state(
        last_error={"node": "gather_evidence", "kind": "x", "reason": "y", "message": "z"}
    )
    assert routing.after_gather_evidence(state, config) == "escalate"


# ----------------------------------------------------------------------------------- diagnose


def test_after_diagnose_confident_known_cause_goes_to_plan(config: HarnessConfig) -> None:
    diagnosis = {"root_cause": RootCause.DISK_FULL.value, "confidence": 0.9}
    assert routing.after_diagnose(_state(diagnosis=diagnosis), config) == "plan"


def test_after_diagnose_unknown_root_cause_escalates(config: HarnessConfig) -> None:
    diagnosis = {"root_cause": RootCause.UNKNOWN.value, "confidence": 0.9}
    assert routing.after_diagnose(_state(diagnosis=diagnosis), config) == "escalate"


def test_after_diagnose_low_confidence_escalates(config: HarnessConfig) -> None:
    diagnosis = {"root_cause": RootCause.DISK_FULL.value, "confidence": 0.01}
    assert routing.after_diagnose(_state(diagnosis=diagnosis), config) == "escalate"


def test_after_diagnose_missing_diagnosis_escalates(config: HarnessConfig) -> None:
    assert routing.after_diagnose(_state(diagnosis=None), config) == "escalate"


def test_after_diagnose_error_escalates(config: HarnessConfig) -> None:
    state = _state(last_error={"node": "diagnose", "kind": "x", "reason": "y", "message": "z"})
    assert routing.after_diagnose(state, config) == "escalate"


# ---------------------------------------------------------------------------------------- plan


def test_after_plan_goes_to_validate_plan(config: HarnessConfig) -> None:
    assert routing.after_plan(_state(), config) == "validate_plan"


def test_after_plan_error_escalates(config: HarnessConfig) -> None:
    state = _state(last_error={"node": "plan", "kind": "x", "reason": "y", "message": "z"})
    assert routing.after_plan(state, config) == "escalate"


# ---------------------------------------------------------------------------------- validate_plan


def test_after_validate_plan_ok_goes_to_approval_gate(config: HarnessConfig) -> None:
    state = _state(validation={"ok": True, "errors": [], "write_step_indexes": []})
    assert routing.after_validate_plan(state, config) == "approval_gate"


def test_after_validate_plan_not_ok_retries_plan_while_attempts_remain(
    config: HarnessConfig,
) -> None:
    state = _state(
        validation={"ok": False, "errors": ["bad"], "write_step_indexes": []},
        plan_attempt=0,
    )
    assert routing.after_validate_plan(state, config) == "plan"


def test_after_validate_plan_not_ok_escalates_once_attempts_exhausted(
    config: HarnessConfig,
) -> None:
    state = _state(
        validation={"ok": False, "errors": ["bad"], "write_step_indexes": []},
        plan_attempt=config.run.max_plan_attempts,
    )
    assert routing.after_validate_plan(state, config) == "escalate"


# ---------------------------------------------------------------------------------- approval_gate


def test_after_approval_gate_approved_goes_to_execute(config: HarnessConfig) -> None:
    approval = {"request": {}, "decision": {"decision": "approved"}}
    assert routing.after_approval_gate(_state(approval=approval), config) == "execute"


def test_after_approval_gate_rejected_retries_plan_while_attempts_remain(
    config: HarnessConfig,
) -> None:
    approval = {"request": {}, "decision": {"decision": "rejected"}}
    state = _state(approval=approval, plan_attempt=0)
    assert routing.after_approval_gate(state, config) == "plan"


def test_after_approval_gate_rejected_escalates_once_attempts_exhausted(
    config: HarnessConfig,
) -> None:
    approval = {"request": {}, "decision": {"decision": "rejected"}}
    state = _state(approval=approval, plan_attempt=config.run.max_plan_attempts)
    assert routing.after_approval_gate(state, config) == "escalate"


# ---------------------------------------------------------------------------------------- execute


def test_after_execute_all_ok_goes_to_verify(config: HarnessConfig) -> None:
    executed = [{"step_index": 0, "ok": True}, {"step_index": 1, "ok": True}]
    assert routing.after_execute(_state(executed_actions=executed), config) == "verify"


def test_after_execute_any_failed_escalates(config: HarnessConfig) -> None:
    executed = [{"step_index": 0, "ok": True}, {"step_index": 1, "ok": False}]
    assert routing.after_execute(_state(executed_actions=executed), config) == "escalate"


def test_after_execute_no_actions_escalates(config: HarnessConfig) -> None:
    assert routing.after_execute(_state(executed_actions=[]), config) == "escalate"


# ----------------------------------------------------------------------------------------- verify


def test_after_verify_passed_goes_to_write_report(config: HarnessConfig) -> None:
    state = _state(verification={"passed": True, "checks": []})
    assert routing.after_verify(state, config) == "write_report"


def test_after_verify_failed_retries_evidence_while_attempts_remain(config: HarnessConfig) -> None:
    state = _state(verification={"passed": False, "checks": []}, plan_attempt=0)
    assert routing.after_verify(state, config) == "gather_evidence"


def test_after_verify_failed_escalates_once_attempts_exhausted(config: HarnessConfig) -> None:
    state = _state(
        verification={"passed": False, "checks": []}, plan_attempt=config.run.max_plan_attempts
    )
    assert routing.after_verify(state, config) == "escalate"


# -------------------------------------------------------------------------------- terminal nodes


def test_after_escalate_always_goes_to_write_report(config: HarnessConfig) -> None:
    assert routing.after_escalate(_state(), config) == "write_report"


def test_after_write_report_ends(config: HarnessConfig) -> None:
    assert routing.after_write_report(_state(), config) == END


def test_after_fail_ends(config: HarnessConfig) -> None:
    assert routing.after_fail(_state(), config) == END


# ------------------------------------------------------------------------- recall_memory


def test_after_recall_memory_goes_to_diagnose(config: HarnessConfig) -> None:
    assert routing.after_recall_memory(_state(), config) == "diagnose"


def test_after_recall_memory_escalates_on_an_error_with_healing_on(config: HarnessConfig) -> None:
    state = _state(
        last_error={
            "node": "recall_memory",
            "kind": "BudgetExceeded",
            "reason": "x",
            "message": "x",
        }
    )
    assert routing.after_recall_memory(state, config) == "escalate"


def test_after_recall_memory_fails_with_healing_off(config: HarnessConfig) -> None:
    config.healing.enabled = False
    state = _state(
        last_error={
            "node": "recall_memory",
            "kind": "BudgetExceeded",
            "reason": "x",
            "message": "x",
        }
    )
    assert routing.after_recall_memory(state, config) == "fail"
