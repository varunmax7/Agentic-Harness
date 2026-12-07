"""`gather_evidence` and `recall_memory` (implementation.md §9.7.3 node contract table).

`gather_evidence` — Reads: alert, evidence, feedback. Writes: evidence, tool_errors,
hypotheses. External: the base sweep (§9.2.1 `evidence.base_sweep`), the first FAILED
upstream job's logs when `evidence.follow_failed_upstream_logs`, and up to
`evidence.max_probes` triage probes from the `triage` LLM call (args validated against the
tool registry; an invalid probe is dropped with a `ToolErrorRecord` note, never fatal). On
error: a tool in `evidence.required_tools` that cannot be called raises
`RequiredToolUnavailable`, which `after_gather_evidence` routes to `escalate`.

`recall_memory` — P7's long-term memory isn't built yet; always returns `[]` plus a
`DEGRADED` healing event, per its own node contract ("never fatal").
"""

from typing import Any

from roc.domain.alert import Alert
from roc.domain.enums import HealingEventType
from roc.domain.evidence import Evidence, ProbeRequest, ToolErrorRecord, TriageOutput
from roc.graph.deps import HarnessDeps
from roc.graph.state import IncidentState
from roc.harness.context import RunCtx
from roc.harness.errors import CircuitOpen, HarnessError, RequiredToolUnavailable
from roc.harness.oracle import oracle_triage
from roc.harness.prompt_vars import TAXONOMY, evidence_digest, read_tool_catalog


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


def _base_sweep_args(tool: str, alert: Alert) -> dict[str, Any]:
    if tool == "get_job_status":
        return {"job_id": alert.job_id, "business_date": str(alert.business_date)}
    if tool == "fetch_logs":
        return {"job_id": alert.job_id}
    if tool == "get_dependency_status":
        return {"job_id": alert.job_id, "business_date": str(alert.business_date)}
    if tool == "get_recent_changes":
        return {}
    raise RequiredToolUnavailable(tool, "no base-sweep arg builder for this tool")


def gather_evidence(state: IncidentState, deps: HarnessDeps) -> dict[str, Any]:
    alert = Alert.model_validate(state["alert"])
    ctx = _ctx(deps)
    evidence: list[dict[str, Any]] = []
    tool_errors: list[dict[str, Any]] = []
    healing_events: list[dict[str, Any]] = []
    next_id = len(state.get("evidence", [])) + 1
    required_tools = set(deps.config.evidence.required_tools)

    def _append_evidence(tool: str, args: dict[str, Any], result: dict[str, Any]) -> None:
        nonlocal next_id
        evidence.append(
            Evidence(
                evidence_id=f"E{next_id}",
                tool=tool,
                args=args,
                ok=True,
                summary=f"{tool} -> {result}"[:300],
                data=result,
                digest=None,
                attempts=1,
                collected_at_sim=deps.clock.now(),
            ).model_dump(mode="json")
        )
        next_id += 1

    dependency_result: dict[str, Any] | None = None
    for tool in deps.config.evidence.base_sweep:
        args = _base_sweep_args(tool, alert)
        required = tool in required_tools
        try:
            result = deps.executor.call_read(tool, args, ctx, required=required)
        except HarnessError as exc:
            if required:
                raise RequiredToolUnavailable(tool, str(exc)) from exc
            if isinstance(exc, CircuitOpen):
                healing_events.append(
                    {
                        "type": HealingEventType.DEGRADED.value,
                        "target": f"tool:{tool}",
                        "detail": "unavailable (breaker open)",
                        "at_sim": deps.clock.now().isoformat(),
                    }
                )
            tool_errors.append(
                ToolErrorRecord(
                    tool=tool,
                    args=args,
                    error_type=type(exc).__name__,
                    message=str(exc),
                    attempts=1,
                    final=True,
                    required=False,
                ).model_dump(mode="json")
            )
            continue
        _append_evidence(tool, args, result)
        if tool == "get_dependency_status":
            dependency_result = result

    if deps.config.evidence.follow_failed_upstream_logs and dependency_result is not None:
        failed_upstream = next(
            (u for u in dependency_result.get("upstream", []) if u.get("status") == "FAILED"), None
        )
        if failed_upstream is not None:
            args = {"job_id": failed_upstream["job_id"]}
            try:
                result = deps.executor.call_read("fetch_logs", args, ctx)
            except HarnessError as exc:
                tool_errors.append(
                    ToolErrorRecord(
                        tool="fetch_logs",
                        args=args,
                        error_type=type(exc).__name__,
                        message=str(exc),
                        attempts=1,
                        final=True,
                        required=False,
                    ).model_dump(mode="json")
                )
            else:
                _append_evidence("fetch_logs", args, result)

    hypotheses: list[str] = []
    budget = dict(state.get("budget") or {})
    oracle_json = (
        oracle_triage(deps.scenario).model_dump(mode="json")
        if deps.run_cfg.llm_mode == "oracle"
        else None
    )
    prompt_version = deps.run_cfg.prompt_set
    try:
        structured = deps.llm.structured(
            "triage",
            prompt_version,
            {
                "alert": alert.model_dump(mode="json"),
                "evidence_digest": evidence_digest(
                    [Evidence.model_validate(e) for e in (state.get("evidence", []) + evidence)]
                ),
                "read_tool_catalog": read_tool_catalog(deps.executor.registry),
                "taxonomy": TAXONOMY,
            },
            TriageOutput,
            oracle_json=oracle_json,
            ctx=ctx,
        )
    except HarnessError as exc:
        # Probes are an enhancement, not a requirement, so a failed triage call degrades to
        # "no probes" rather than failing the node — but it must not vanish silently, or an
        # incident diagnosed off the base sweep alone looks indistinguishable from one that
        # had its probes.
        structured = None
        healing_events.append(
            {
                "type": HealingEventType.DEGRADED.value,
                "target": "llm:triage",
                "detail": f"triage call failed, continuing without probes: {exc}",
                "at_sim": deps.clock.now().isoformat(),
            }
        )

    probes: list[ProbeRequest] = []
    prompt_versions = dict(state.get("prompt_versions") or {})
    if structured is not None:
        hypotheses = [rc.value for rc in structured.data.hypotheses]
        probes = structured.data.probes[: deps.config.evidence.max_probes]
        budget["llm_calls"] = budget.get("llm_calls", 0) + structured.attempts
        budget["tokens_in"] = budget.get("tokens_in", 0) + structured.tokens_in
        budget["tokens_out"] = budget.get("tokens_out", 0) + structured.tokens_out
        budget["cost_usd"] = budget.get("cost_usd", 0.0) + structured.cost_usd
        prompt_versions["triage"] = prompt_version

    for probe in probes:
        try:
            spec = deps.executor.registry.get(probe.tool)
            if spec.kind.value != "READ":
                raise HarnessError(f"{probe.tool} is not a read tool, cannot be a probe")
            result = deps.executor.call_read(probe.tool, probe.args, ctx)
        except (HarnessError, KeyError) as exc:
            tool_errors.append(
                ToolErrorRecord(
                    tool=probe.tool,
                    args=probe.args,
                    error_type=type(exc).__name__,
                    message=str(exc),
                    attempts=1,
                    final=True,
                    required=False,
                ).model_dump(mode="json")
            )
            continue
        _append_evidence(probe.tool, probe.args, result)

    budget["tool_calls"] = sum(deps.executor.call_counts.values())

    return {
        "evidence": evidence,
        "tool_errors": tool_errors,
        "hypotheses": hypotheses,
        "healing_events": healing_events,
        "budget": budget,
        "prompt_versions": prompt_versions,
    }


def recall_memory(state: IncidentState, deps: HarnessDeps) -> dict[str, Any]:
    del state  # P7's long-term memory isn't built yet; always degrades, never fatal
    return {
        "memory_hits": [],
        "healing_events": [
            {
                "type": HealingEventType.DEGRADED.value,
                "target": "memory",
                "detail": "roc.harness.memory not built yet (P7)",
                "at_sim": deps.clock.now().isoformat(),
            }
        ],
    }
