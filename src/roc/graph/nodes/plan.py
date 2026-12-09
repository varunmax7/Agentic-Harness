"""`plan` and `validate_plan` (implementation.md §9.7.3 node contract table).

`plan` — Reads: diagnosis, evidence, feedback, plan_attempt. Writes: plan, plan_attempt + 1.
External: candidate runbooks (same root cause, plus the 2 nearest by text) and the `plan` LLM
call; `plan_id` = `{incident_id}-P{attempt}`. The LLM only picks a runbook and its steps —
the harness adds each step's index and copies the runbook's `until`/`wait` onto check steps,
so timing and polling are never model-authored.

`validate_plan` — Reads: plan, alert, diagnosis, evidence. Writes: validation, feedback, and
the evidence from any `confirm` read. The check itself is `roc.knowledge.runbooks.match_plan`
(§9.4.2, deterministic); `confirm` reads go through the executor, read-only. Routing decides
what an invalid plan means (re-plan while attempts remain, else escalate).
"""

import difflib
from typing import Any

from roc.domain.alert import Alert
from roc.domain.diagnosis import Diagnosis
from roc.domain.evidence import Evidence
from roc.domain.ids import canonical_json, new_plan_id
from roc.domain.plan import PlanLLMOutput, PlanStep, RemediationPlan
from roc.graph.deps import HarnessDeps
from roc.graph.prompting import build_variables, counter, manifests
from roc.graph.state import IncidentState
from roc.harness.context import RunCtx
from roc.harness.errors import HarnessError, NoRunbookMatch
from roc.harness.oracle import OracleError, oracle_plan
from roc.harness.prompt_vars import evidence_section, feedback_text
from roc.knowledge.runbooks import Runbook, RunbookError, align_steps, match_plan

CANDIDATE_NEAREST = 2


def _ctx(deps: HarnessDeps, state: IncidentState, plan: RemediationPlan | None = None) -> RunCtx:
    run_cfg = deps.run_cfg
    return RunCtx(
        run_id=run_cfg.run_id,
        thread_id=run_cfg.thread_id,
        incident_id=run_cfg.incident_id,
        plan_id=plan.plan_id if plan else "",
        approval_id="",
        runbook_id=plan.runbook_id if plan else "",
        state=dict(state),
    )


def _runbook_text(rb: Runbook) -> str:
    return f"{rb.title}\n{' '.join(rb.symptoms)}\n{rb.body}"


def candidate_runbooks(
    runbooks: dict[str, Runbook], diagnosis: Diagnosis, alert: Alert
) -> list[Runbook]:
    """Every runbook for the diagnosed root cause, plus the `CANDIDATE_NEAREST` closest by text.

    The text score is `difflib`'s ratio against the alert + diagnosis summary, so candidate
    selection is deterministic (no embeddings here — that is P7's memory, not planning).
    """
    matching = [rb for _, rb in sorted(runbooks.items()) if rb.root_cause is diagnosis.root_cause]
    query = f"{alert.summary} {diagnosis.summary}"
    others = [rb for _, rb in sorted(runbooks.items()) if rb not in matching]
    nearest = sorted(
        others,
        key=lambda rb: (
            -difflib.SequenceMatcher(None, query, _runbook_text(rb)).ratio(),
            rb.id,
        ),
    )[:CANDIDATE_NEAREST]
    return [*matching, *nearest]


def _candidates_text(candidates: list[Runbook]) -> str:
    return "\n\n".join(
        f"--- {rb.id}: {rb.title} (root_cause={rb.root_cause.value}) ---\n{rb.body}"
        for rb in candidates
    )


def _enrich_steps(
    output: PlanLLMOutput, runbook: Runbook | None, default_wait: dict[str, int]
) -> list[PlanStep]:
    """Index the LLM's steps and copy the runbook's `until`/`wait` onto check steps.

    If the plan does not align with the runbook, the steps are indexed but left un-enriched —
    `validate_plan` is the place that rejects a mis-aligned plan, with proper feedback.
    """
    raw = [s.model_dump(mode="json") for s in output.steps]
    aligned: list[Any] = [None] * len(raw)
    if runbook is not None:
        try:
            aligned = [rb_step for _, rb_step in align_steps(raw, runbook)]
        except RunbookError:
            aligned = [None] * len(raw)

    steps: list[PlanStep] = []
    for index, (step_out, rb_step) in enumerate(zip(output.steps, aligned, strict=True)):
        until = rb_step.until if rb_step is not None else None
        wait = (rb_step.wait or default_wait) if rb_step is not None else None
        steps.append(
            PlanStep(
                index=index,
                kind=step_out.kind,
                tool=step_out.tool,
                args=step_out.args,
                rationale=step_out.rationale,
                until=until if step_out.kind == "check" else None,
                wait=wait if step_out.kind == "check" else None,
            )
        )
    return steps


def plan(state: IncidentState, deps: HarnessDeps) -> dict[str, Any]:
    alert = Alert.model_validate(state["alert"])
    diagnosis = Diagnosis.model_validate(state["diagnosis"])
    # I5: evidence reaches this node as JSON, so validate it before anything reads it.
    evidence = [
        Evidence.model_validate(e).model_dump(mode="json") for e in state.get("evidence", [])
    ]
    attempt = state.get("plan_attempt", 0) + 1

    candidates = candidate_runbooks(deps.runbooks, diagnosis, alert)
    if not candidates:
        raise NoRunbookMatch(f"no runbook for root cause {diagnosis.root_cause.value}")

    try:
        oracle_json = (
            oracle_plan(
                deps.scenario,
                runbooks=deps.runbooks,
                state={
                    "alert": alert.model_dump(mode="json"),
                    "diagnosis": diagnosis.model_dump(mode="json"),
                    "evidence": list(state.get("evidence", [])),
                },
            ).model_dump(mode="json")
            if deps.run_cfg.llm_mode == "oracle"
            else None
        )
    except OracleError as exc:  # a scenario the oracle cannot build a plan for at all
        raise NoRunbookMatch(str(exc)) from exc

    prompt_version = deps.run_cfg.prompt_set
    alert_json = alert.model_dump(mode="json")
    diagnosis_json = diagnosis.model_dump(mode="json")
    variables, manifest = build_variables(
        deps,
        "plan",
        prompt_version,
        parts={
            "alert": canonical_json(alert_json),
            "diagnosis": canonical_json(diagnosis_json),
            "candidate_runbooks": _candidates_text(candidates),
            "evidence_digest": evidence_section(
                evidence, list(state.get("tool_errors", [])), counter(deps)
            ),
            "feedback": feedback_text(state.get("feedback", [])),
        },
        raw={"alert": alert_json, "diagnosis": diagnosis_json},
    )
    result = deps.llm.structured(
        "plan",
        prompt_version,
        variables,
        PlanLLMOutput,
        oracle_json=oracle_json,
        ctx=_ctx(deps, state),
        context_manifest=manifest,
    )

    runbook = deps.runbooks.get(result.data.runbook_id)
    default_wait = deps.config.checks.default_wait.model_dump(mode="json")
    remediation = RemediationPlan(
        plan_id=new_plan_id(deps.run_cfg.incident_id, attempt),
        attempt=attempt,
        runbook_id=result.data.runbook_id,
        steps=_enrich_steps(result.data, runbook, default_wait),
        expected_outcome=result.data.expected_outcome,
        rollback=result.data.rollback,
    )

    budget = dict(state.get("budget") or {})
    budget["llm_calls"] = budget.get("llm_calls", 0) + result.attempts
    budget["tokens_in"] = budget.get("tokens_in", 0) + result.tokens_in
    budget["tokens_out"] = budget.get("tokens_out", 0) + result.tokens_out
    budget["cost_usd"] = budget.get("cost_usd", 0.0) + result.cost_usd
    prompt_versions = dict(state.get("prompt_versions") or {})
    prompt_versions["plan"] = prompt_version

    return {
        "plan": remediation.model_dump(mode="json"),
        "plan_attempt": attempt,
        "budget": budget,
        "prompt_versions": prompt_versions,
        **manifests(state, "plan", manifest),
    }


def validate_plan(state: IncidentState, deps: HarnessDeps) -> dict[str, Any]:
    remediation = RemediationPlan.model_validate(state["plan"])
    runbook = deps.runbooks.get(remediation.runbook_id)
    if runbook is None:
        return {
            "validation": {
                "ok": False,
                "errors": [f"unknown runbook {remediation.runbook_id!r}"],
                "write_step_indexes": [],
            },
            "feedback": [f"plan named unknown runbook {remediation.runbook_id!r}"],
        }

    ctx = _ctx(deps, state, remediation)
    confirm_evidence: list[dict[str, Any]] = []
    next_id = len(state.get("evidence", [])) + 1

    def confirm_reader(tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """A read-only `confirm` probe (§9.4.2), through the executor, recorded as evidence."""
        nonlocal next_id
        try:
            result = deps.executor.call_read(tool, args, ctx)
        except HarnessError:
            return {}
        confirm_evidence.append(
            Evidence(
                evidence_id=f"E{next_id}",
                tool=tool,
                args=args,
                ok=True,
                summary=f"confirm {tool} -> {result}"[:300],
                data=result,
                digest=None,
                attempts=1,
                collected_at_sim=deps.clock.now(),
            ).model_dump(mode="json")
        )
        next_id += 1
        return result

    match_state = {
        "alert": state.get("alert", {}),
        "diagnosis": state.get("diagnosis") or {},
        "evidence": list(state.get("evidence", [])),
    }
    validation = match_plan(
        [s.model_dump(mode="json") for s in remediation.steps],
        runbook,
        match_state,
        confirm_reader=confirm_reader,
    )

    budget = dict(state.get("budget") or {})
    budget["tool_calls"] = sum(deps.executor.call_counts.values())

    return {
        "validation": validation.model_dump(mode="json"),
        "feedback": [f"plan validation: {e}" for e in validation.errors]
        if not validation.ok
        else [],
        "evidence": confirm_evidence,
        "budget": budget,
    }
