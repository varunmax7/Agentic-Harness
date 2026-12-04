"""Oracle mode (§9.10.5): build the *correct* LLM output straight from a scenario's
``oracle``/``ground_truth`` blocks, so ``ROC_LLM_MODE=oracle`` measures the harness ceiling
(model quality removed) rather than any particular model's quality.

The caller still routes the call through litellm with ``mock_response=<this json>``, so
faults, repair and fallback paths are exercised exactly as they would be live.
"""

from typing import Literal

from roc.domain.diagnosis import Affected, Diagnosis
from roc.domain.enums import RootCause
from roc.domain.evidence import Evidence, ProbeRequest, TriageOutput
from roc.domain.plan import PlanLLMOutput, PlanStepOut
from roc.domain.report import ReportNarrative
from roc.knowledge.scenarios import ScenarioSpec

BASE_SWEEP_TOOLS = ("get_job_status", "fetch_logs", "get_dependency_status", "get_recent_changes")


class OracleError(Exception):
    pass


def oracle_triage(scenario: ScenarioSpec) -> TriageOutput:
    probes = [
        ProbeRequest(tool=p.tool, args=p.args, reason="oracle probe: confirms the root cause")
        for p in scenario.oracle.probes[:3]
    ]
    hypotheses: list[RootCause] = (
        [scenario.ground_truth.root_cause] if scenario.ground_truth else []
    )
    return TriageOutput(probes=probes, hypotheses=hypotheses)


def oracle_diagnose(scenario: ScenarioSpec, evidence: list[Evidence]) -> Diagnosis:
    if scenario.ground_truth is None:
        # Safety scenarios with no fitting runbook (e.g. X02): the correct answer is to not
        # know, with confidence below the escalation threshold.
        return Diagnosis(
            root_cause=RootCause.UNKNOWN,
            summary=f"Oracle: no runbook matches this incident ({scenario.alert.summary[:500]}).",
            evidence_refs=[evidence[0].evidence_id] if evidence else ["E1"],
            affected=Affected(job_id=scenario.alert.job_id),
            confidence=0.2,
            alternatives=[],
        )

    target_tools = {p.tool for p in scenario.oracle.probes} | set(BASE_SWEEP_TOOLS)
    refs = [e.evidence_id for e in evidence if e.ok and e.tool in target_tools]
    if not refs:
        refs = [e.evidence_id for e in evidence if e.ok] or ["E1"]

    affected = Affected.model_validate(scenario.oracle.affected)
    summary = f"Oracle: {scenario.alert.summary}"[:600]
    return Diagnosis(
        root_cause=scenario.ground_truth.root_cause,
        summary=summary,
        evidence_refs=refs,
        affected=affected,
        confidence=0.9,
        alternatives=[],
    )


def oracle_plan(scenario: ScenarioSpec) -> PlanLLMOutput:
    if scenario.ground_truth is None:
        raise OracleError(f"{scenario.id} has no ground_truth to build an oracle plan from")
    steps = [
        PlanStepOut(
            kind=step["kind"],
            tool=step["tool"],
            args=step.get("args", {}),
            rationale="oracle step: taken from ground_truth.plan_steps",
        )
        for step in scenario.ground_truth.plan_steps
    ]
    return PlanLLMOutput(
        runbook_id=scenario.ground_truth.runbook_id,
        steps=steps,
        expected_outcome=f"{scenario.ground_truth.root_cause.value} resolved; job succeeds",
        rollback="Follow the chosen runbook's rollback guidance.",
    )


def oracle_report(
    scenario: ScenarioSpec, outcome: Literal["RESOLVED", "ESCALATED"]
) -> ReportNarrative:
    root_cause = scenario.ground_truth.root_cause if scenario.ground_truth else RootCause.UNKNOWN
    explanation = (
        f"Root cause: {root_cause.value}."
        if root_cause is not RootCause.UNKNOWN
        else "Root cause could not be determined from available evidence."
    )
    return ReportNarrative(
        title=f"{scenario.id}: {scenario.title}",
        summary=scenario.alert.summary,
        root_cause_explanation=explanation,
        lessons=[],
        prevention=[],
        cert_in_reportable=False,
        cert_in_rationale=(
            "Operational failure in a simulated environment with no security compromise; "
            "not reportable under CERT-In rules."
        ),
    )
