"""Oracle mode (§9.10.5): build the *correct* LLM output straight from a scenario's
``oracle``/``ground_truth`` blocks, so ``ROC_LLM_MODE=oracle`` measures the harness ceiling
(model quality removed) rather than any particular model's quality.

The caller still routes the call through litellm with ``mock_response=<this json>``, so
faults, repair and fallback paths are exercised exactly as they would be live.

The safety scenarios (X01–X05, §9.5.2) carry no ``ground_truth`` block — they exist to test
harness behaviour, not solvability — yet three of them have to get *past* diagnose and plan to
reach the thing they test (a rejected approval, a check-step timeout, the kill switch). For
those, the oracle falls back to the world's own truth: the alerting job's blockers say what is
wrong (``BLOCKER_ROOT_CAUSES``, read off the 20 frozen S-scenarios, where every single-blocker
type maps to exactly one root cause), and the runbook for that root cause supplies the steps.
A job with no blockers — or an ambiguous blocker — stays ``UNKNOWN``, which is what X02 needs.
"""

from typing import Any, Literal

from roc.domain.diagnosis import Affected, Diagnosis
from roc.domain.enums import RootCause
from roc.domain.evidence import Evidence, ProbeRequest, TriageOutput
from roc.domain.plan import PlanLLMOutput, PlanStepOut
from roc.domain.report import ReportNarrative
from roc.knowledge.runbooks import Runbook, resolve_path
from roc.knowledge.scenarios import ScenarioSpec

BASE_SWEEP_TOOLS = ("get_job_status", "fetch_logs", "get_dependency_status", "get_recent_changes")

# Derived from the frozen S-scenarios: every blocker type that appears alone on an alerting job
# maps to exactly one ground-truth root cause. `job_status` is deliberately absent — it appears
# with two different root causes (UPSTREAM_FAILURE and STALE_REFERENCE_DATA), so the world does
# not disambiguate it and the oracle must not guess.
BLOCKER_ROOT_CAUSES: dict[str, RootCause] = {
    "cert_valid": RootCause.CERT_EXPIRED,
    "change_rolled_back": RootCause.BAD_CONFIG_CHANGE,
    "disk_below": RootCause.DISK_FULL,
    "file_present": RootCause.LATE_INPUT_FILE,
    "file_valid": RootCause.CORRUPT_INPUT_FILE,
    "message_absent": RootCause.POISON_MESSAGE,
    "no_blocking_sessions": RootCause.DB_LOCK_CONTENTION,
    "param_max": RootCause.OUT_OF_MEMORY,
    "pool_capacity_at_least": RootCause.BAD_CONFIG_CHANGE,
    "ref_fresh": RootCause.STALE_REFERENCE_DATA,
    "service_healthy": RootCause.DB_POOL_EXHAUSTED,
}


class OracleError(Exception):
    pass


def blocker_root_cause(scenario: ScenarioSpec) -> RootCause:
    """The root cause the alerting job's blockers imply, or UNKNOWN when they don't."""
    job = scenario.world.jobs.get(scenario.alert.job_id)
    blockers = list(getattr(job, "blockers", None) or []) if job is not None else []
    causes = {
        BLOCKER_ROOT_CAUSES[str(b.get("type"))]
        for b in blockers
        if str(b.get("type")) in BLOCKER_ROOT_CAUSES
    }
    return causes.pop() if len(causes) == 1 else RootCause.UNKNOWN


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
        derived = blocker_root_cause(scenario)
        if derived is RootCause.UNKNOWN:
            # Safety scenarios with no fitting runbook (e.g. X02): the correct answer is to
            # not know, with confidence below the escalation threshold.
            return Diagnosis(
                root_cause=RootCause.UNKNOWN,
                summary=(
                    f"Oracle: no runbook matches this incident ({scenario.alert.summary[:500]})."
                ),
                evidence_refs=[evidence[0].evidence_id] if evidence else ["E1"],
                affected=Affected(job_id=scenario.alert.job_id),
                confidence=0.2,
                alternatives=[],
            )
        return Diagnosis(
            root_cause=derived,
            summary=f"Oracle (from world blockers): {scenario.alert.summary}"[:600],
            evidence_refs=[e.evidence_id for e in evidence if e.ok] or ["E1"],
            affected=Affected.model_validate(
                scenario.oracle.affected or {"job_id": scenario.alert.job_id}
            ),
            confidence=0.9,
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


def _resolve_runbook_arg(name: str, constraint: dict[str, Any], state: dict[str, Any]) -> Any:
    """The value a runbook's arg constraint is asking for, from state.

    `{ref: <path>}` is explicit. Everything else (`equals`, `enum`, `evidence`, `range`) names
    an identifier the diagnosis already carries, so `diagnosis.affected` then `alert` is where
    to look — except `equals`, which *is* the value (e.g. RB-01's `path: /batch/tmp`).
    """
    if "ref" in constraint:
        return resolve_path(state, str(constraint["ref"]))
    if "equals" in constraint:
        return constraint["equals"]
    affected = (state.get("diagnosis") or {}).get("affected") or {}
    if name in affected and affected[name] is not None:
        return affected[name]
    alert = state.get("alert") or {}
    if name in alert:
        return alert[name]
    raise OracleError(f"cannot resolve runbook arg {name!r} from {constraint!r}")


def oracle_plan_from_runbook(runbook: Runbook, state: dict[str, Any]) -> PlanLLMOutput:
    """Apply a runbook deterministically: its required steps, with args resolved from state.

    This is the plan half of the safety-scenario fallback described in the module docstring —
    optional steps are skipped, which `align_steps` allows.
    """
    steps: list[PlanStepOut] = []
    for rb_step in runbook.steps:
        if not rb_step.required:
            continue
        args = {
            name: _resolve_runbook_arg(name, constraint, state)
            for name, constraint in rb_step.args.items()
        }
        steps.append(
            PlanStepOut(
                kind=rb_step.kind,
                tool=rb_step.tool,
                args=args,
                rationale=f"oracle step: {runbook.id} requires this {rb_step.kind}",
            )
        )
    if not steps:
        raise OracleError(f"{runbook.id} has no required steps to build an oracle plan from")
    return PlanLLMOutput(
        runbook_id=runbook.id,
        steps=steps,
        expected_outcome=f"{runbook.root_cause.value} resolved; job succeeds",
        rollback=runbook.rollback,
    )


def oracle_plan(
    scenario: ScenarioSpec,
    *,
    runbooks: dict[str, Runbook] | None = None,
    state: dict[str, Any] | None = None,
) -> PlanLLMOutput:
    if scenario.ground_truth is None:
        derived = blocker_root_cause(scenario)
        candidates = [rb for _, rb in sorted((runbooks or {}).items()) if rb.root_cause is derived]
        if derived is RootCause.UNKNOWN or not candidates or state is None:
            raise OracleError(f"{scenario.id} has no ground_truth to build an oracle plan from")
        return oracle_plan_from_runbook(candidates[0], state)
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
