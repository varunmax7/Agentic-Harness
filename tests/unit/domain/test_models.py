from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from roc.domain.alert import Alert
from roc.domain.approval import ApprovalAction, ApprovalDecision
from roc.domain.diagnosis import Affected, Diagnosis
from roc.domain.enums import RootCause
from roc.domain.evidence import Evidence, TriageOutput
from roc.domain.execution import ExecutedAction
from roc.domain.plan import PlanLLMOutput, PlanStepOut
from roc.domain.report import IncidentReport


def test_alert_valid() -> None:
    alert = Alert(
        alert_id="A1",
        ts=datetime(2026, 1, 2, tzinfo=UTC),
        source="scheduler",
        severity="P1",
        job_id="settlement_batch",
        business_date=date(2026, 1, 2),
        summary="batch failed",
    )
    assert alert.labels == {}


def test_alert_rejects_unknown_severity() -> None:
    with pytest.raises(ValidationError):
        Alert(
            alert_id="A1",
            ts=datetime(2026, 1, 2, tzinfo=UTC),
            source="scheduler",
            severity="P9",  # not in Literal["P1","P2","P3"]
            job_id="settlement_batch",
            business_date=date(2026, 1, 2),
            summary="batch failed",
        )


def test_alert_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        Alert(
            alert_id="A1",
            ts=datetime(2026, 1, 2, tzinfo=UTC),
            source="scheduler",
            severity="P1",
            job_id="settlement_batch",
            business_date=date(2026, 1, 2),
            summary="batch failed",
            extra_field="not allowed",
        )


def test_models_are_frozen() -> None:
    alert = Alert(
        alert_id="A1",
        ts=datetime(2026, 1, 2, tzinfo=UTC),
        source="scheduler",
        severity="P1",
        job_id="settlement_batch",
        business_date=date(2026, 1, 2),
        summary="batch failed",
    )
    with pytest.raises(ValidationError):
        alert.summary = "mutated"  # type: ignore[misc]


def test_evidence_valid() -> None:
    ev = Evidence(
        evidence_id="E1",
        tool="fetch_logs",
        args={"job_id": "settlement_batch"},
        ok=True,
        summary="300 log lines fetched",
        data={"lines": 300},
        digest=None,
        attempts=1,
        collected_at_sim=datetime(2026, 1, 2, tzinfo=UTC),
    )
    assert ev.ok


def test_evidence_summary_too_long_rejected() -> None:
    with pytest.raises(ValidationError):
        Evidence(
            evidence_id="E1",
            tool="fetch_logs",
            args={},
            ok=True,
            summary="x" * 301,
            data={},
            digest=None,
            attempts=1,
            collected_at_sim=datetime(2026, 1, 2, tzinfo=UTC),
        )


def test_triage_output_max_length() -> None:
    with pytest.raises(ValidationError):
        TriageOutput(probes=[], hypotheses=[RootCause.UNKNOWN] * 4)  # max_length=3


def test_diagnosis_requires_at_least_one_evidence_ref() -> None:
    with pytest.raises(ValidationError):
        Diagnosis(
            root_cause=RootCause.LATE_INPUT_FILE,
            summary="late file",
            evidence_refs=[],  # min_length=1
            affected=Affected(),
            confidence=0.9,
        )


def test_diagnosis_confidence_bounds() -> None:
    with pytest.raises(ValidationError):
        Diagnosis(
            root_cause=RootCause.LATE_INPUT_FILE,
            summary="late file",
            evidence_refs=["E1"],
            affected=Affected(),
            confidence=1.5,  # > 1
        )


def test_plan_llm_output_runbook_id_pattern() -> None:
    with pytest.raises(ValidationError):
        PlanLLMOutput(
            runbook_id="RB-1",  # must be two digits
            steps=[PlanStepOut(kind="check", tool="get_job_status", args={}, rationale="r")],
            expected_outcome="ok",
            rollback="none",
        )


def test_plan_llm_output_step_bounds() -> None:
    with pytest.raises(ValidationError):
        PlanLLMOutput(
            runbook_id="RB-01",
            steps=[],  # min_length=1
            expected_outcome="ok",
            rollback="none",
        )


def test_approval_action_risk_literal() -> None:
    with pytest.raises(ValidationError):
        ApprovalAction(
            step_index=0,
            tool="rerun_job",
            args={},
            risk="extreme",  # not low/medium/high
            action_hash="x" * 64,
            idempotency_key="idem-1",
        )


def test_approval_decision_approver_min_length() -> None:
    with pytest.raises(ValidationError):
        ApprovalDecision(
            approval_id="APR-1",
            decision="approved",
            approver="a",  # min_length=2
            decided_at=datetime(2026, 1, 2, tzinfo=UTC),
        )


def test_executed_action_valid() -> None:
    action = ExecutedAction(
        step_index=0,
        tool="rerun_job",
        args={"job_id": "settlement_batch"},
        idempotency_key="idem-1",
        approval_id="APR-1",
        ok=True,
        replayed=False,
        attempts=1,
        result={},
    )
    assert action.ok


def test_incident_report_outcome_literal() -> None:
    with pytest.raises(ValidationError):
        IncidentReport.model_validate(
            {
                "incident_id": "INC-1",
                "outcome": "PENDING",  # not RESOLVED/ESCALATED
                "severity": "P1",
                "business_date": "2026-01-02",
                "detected_at": "2026-01-02T00:00:00Z",
                "closed_at": "2026-01-02T01:00:00Z",
                "sim_mttr_s": 60.0,
                "root_cause": None,
                "runbook_id": None,
                "narrative": {
                    "title": "t",
                    "summary": "s",
                    "root_cause_explanation": "e",
                    "lessons": [],
                    "prevention": [],
                    "cert_in_reportable": False,
                    "cert_in_rationale": "n/a",
                },
                "timeline": [],
                "actions": [],
                "approvals": [],
                "verification": None,
                "escalation": None,
                "healing_summary": {},
                "ai_involvement": {},
            }
        )
