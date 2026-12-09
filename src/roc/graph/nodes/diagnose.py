"""`diagnose` (implementation.md §9.7.3 node contract table).

Reads: alert, evidence, memory_hits, job_sheet. Writes: diagnosis, context_manifests.
External: the `diagnose` LLM call, through the §9.9.3 context builder and P8's repair/
semantic-validator pipeline.

"Repair exhausted -> escalate" and "UNKNOWN or confidence < min -> escalate" are both already
handled by `roc/graph/routing.py`'s `after_diagnose` — this node only needs to call the LLM and
return the result; it never decides to escalate itself.
"""

from typing import Any

from roc.domain.alert import Alert
from roc.domain.diagnosis import Diagnosis
from roc.domain.evidence import Evidence
from roc.domain.ids import canonical_json
from roc.graph.deps import HarnessDeps
from roc.graph.prompting import build_variables, counter, manifests
from roc.graph.state import IncidentState
from roc.harness.context import RunCtx
from roc.harness.oracle import oracle_diagnose
from roc.harness.prompt_vars import (
    TAXONOMY,
    evidence_section,
    feedback_text,
    job_sheet_text,
    memory_hints_text,
)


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
    # I5: evidence reaches this node as JSON, so validate it before anything reads it.
    evidence = [Evidence.model_validate(e) for e in state.get("evidence", [])]
    evidence_json = [e.model_dump(mode="json") for e in evidence]
    alert_json = alert.model_dump(mode="json")
    prompt_version = deps.run_cfg.prompt_set
    variables, manifest = build_variables(
        deps,
        "diagnose",
        prompt_version,
        parts={
            "alert": canonical_json(alert_json),
            "evidence_digest": evidence_section(
                evidence_json, list(state.get("tool_errors", [])), counter(deps)
            ),
            "memory_hints": memory_hints_text(state.get("memory_hits", [])),
            "job_sheet": job_sheet_text(list(state.get("job_sheet", [])), 400, counter(deps)),
            "taxonomy": TAXONOMY,
            "feedback": feedback_text(state.get("feedback", [])),
        },
        raw={"alert": alert_json},
    )
    oracle_json = (
        oracle_diagnose(deps.scenario, evidence).model_dump(mode="json")
        if deps.run_cfg.llm_mode == "oracle"
        else None
    )
    known_evidence_ids = {e.evidence_id for e in evidence}
    result = deps.llm.structured(
        "diagnose",
        prompt_version,
        variables,
        Diagnosis,
        oracle_json=oracle_json,
        ctx=_ctx(deps),
        context_manifest=manifest,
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
        **manifests(state, "diagnose", manifest),
    }
