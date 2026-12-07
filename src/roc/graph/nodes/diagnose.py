"""`diagnose` (implementation.md §9.7.3 node contract table).

Reads: alert, evidence, memory_hints, job_sheet. Writes: diagnosis. External: the `diagnose`
LLM call. "Repair exhausted -> escalate" (P8 isn't built; an `LLMError` here just propagates
as `last_error`) and "UNKNOWN or confidence < min -> escalate" are both already handled by
`roc/graph/routing.py`'s `after_diagnose` — this node only needs to call the LLM and return
the result; it never decides to escalate itself.
"""

from typing import Any

from roc.domain.alert import Alert
from roc.domain.diagnosis import Diagnosis
from roc.domain.evidence import Evidence
from roc.domain.report import MemoryHit
from roc.graph.deps import HarnessDeps
from roc.graph.state import IncidentState
from roc.harness.context import RunCtx
from roc.harness.oracle import oracle_diagnose
from roc.harness.prompt_vars import TAXONOMY, evidence_digest


def _ctx(deps: HarnessDeps) -> RunCtx:
    run_cfg = deps.run_cfg
    return RunCtx(
        run_id=run_cfg.run_id,
        thread_id=run_cfg.thread_id,
        incident_id=run_cfg.incident_id,
        plan_id="",
        approval_id="",
        runbook_id="",
    )


def _memory_hints_text(hits: list[dict[str, Any]]) -> str:
    if not hits:
        return "(no past incidents recalled)"
    rendered = [MemoryHit.model_validate(h) for h in hits]
    return "\n".join(
        f"{h.incident_id}: {h.root_cause.value} ({h.runbook_id}), distance={h.distance:.2f} "
        f"-- {h.summary}"
        for h in rendered
    )


def _job_sheet_text(entries: list[dict[str, Any]]) -> str:
    if not entries:
        return "(no prior node activity)"
    return "\n".join(f"{e.get('node')}: status={e.get('status')} ok={e.get('ok')}" for e in entries)


def _feedback_text(feedback: list[str]) -> str:
    return "\n".join(feedback) if feedback else "(none)"


def _evidence_refs_exist(known_ids: set[str]) -> Any:
    """§9.11.4 step 3's semantic validator for `Diagnosis.evidence_refs`: catches the
    `hallucinated_ref` fault variant, which is syntactically valid JSON that strict parse and
    Pydantic would otherwise accept outright."""

    def validator(parsed: dict[str, Any]) -> list[str]:
        refs = parsed.get("evidence_refs")
        if not isinstance(refs, list):
            return []
        unknown = [str(r) for r in refs if str(r) not in known_ids]
        return [f"evidence_refs references unknown evidence id(s): {unknown}"] if unknown else []

    return validator


def diagnose(state: IncidentState, deps: HarnessDeps) -> dict[str, Any]:
    alert = Alert.model_validate(state["alert"])
    evidence = [Evidence.model_validate(e) for e in state.get("evidence", [])]
    variables = {
        "alert": alert.model_dump(mode="json"),
        "evidence_digest": evidence_digest(evidence),
        "memory_hints": _memory_hints_text(state.get("memory_hits", [])),
        "job_sheet": _job_sheet_text(state.get("job_sheet", [])),
        "taxonomy": TAXONOMY,
        "feedback": _feedback_text(state.get("feedback", [])),
    }
    oracle_json = (
        oracle_diagnose(deps.scenario, evidence).model_dump(mode="json")
        if deps.run_cfg.llm_mode == "oracle"
        else None
    )
    prompt_version = deps.run_cfg.prompt_set
    known_evidence_ids = {e.evidence_id for e in evidence}
    result = deps.llm.structured(
        "diagnose",
        prompt_version,
        variables,
        Diagnosis,
        oracle_json=oracle_json,
        ctx=_ctx(deps),
        semantic_validators=[_evidence_refs_exist(known_evidence_ids)],
    )

    budget = dict(state.get("budget") or {})
    budget["llm_calls"] = budget.get("llm_calls", 0) + result.attempts
    budget["tokens_in"] = budget.get("tokens_in", 0) + result.tokens_in
    budget["tokens_out"] = budget.get("tokens_out", 0) + result.tokens_out
    budget["cost_usd"] = budget.get("cost_usd", 0.0) + result.cost_usd

    prompt_versions = dict(state.get("prompt_versions") or {})
    prompt_versions["diagnose"] = prompt_version

    return {
        "diagnosis": result.data.model_dump(mode="json"),
        "budget": budget,
        "prompt_versions": prompt_versions,
    }
