"""`escalate`, `write_report` and `fail` (implementation.md §9.7.3 node contract table).

`escalate` — Reads everything, writes the escalation packet, pages on-call through the
executor (best effort — a notify failure must not stop the escalation) and audits `escalated`
(a span event on the enclosing `node.escalate` span, per §9.12.2, which carries its event_id).
Its contract says it never raises, so every external call here is guarded.

`write_report` — Reads everything, writes `var/reports/<incident_id>.{md,json}`, updates the
`incidents` row, upserts RESOLVED incidents into long-term memory (P7.5), audits
`report_written` inside its `report.write` span (§9.12.2), and returns the terminal status.
Every fact comes from the harness; only the narrative comes from the LLM, and when that call
fails the node falls back to a deterministic narrative built from the same facts (per its
"on error" column).

`fail` — Records `last_error` as the run's failure and audits `run_failed`.
"""

import json
from collections import Counter
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from roc.domain.alert import Alert
from roc.domain.enums import EscalationReason, HealingEventType, IncidentStatus, RootCause
from roc.domain.ids import canonical_json, new_event_id
from roc.domain.report import (
    EscalationPacket,
    IncidentReport,
    ReportNarrative,
    TimelineEntry,
)
from roc.graph.deps import HarnessDeps
from roc.graph.prompting import build_variables, counter, manifests
from roc.graph.state import IncidentState
from roc.harness import audit, telemetry
from roc.harness.context import RunCtx
from roc.harness.context.digest import EvidenceDigest
from roc.harness.db import HarnessConn
from roc.harness.errors import HarnessError
from roc.harness.oracle import oracle_report
from roc.harness.prompt_vars import job_sheet_text
from roc.runtime.crash import crash_point

# `last_error["kind"]` (an exception class name) -> the reason to escalate under.
ERROR_REASONS: dict[str, EscalationReason] = {
    "RequiredToolUnavailable": EscalationReason.REQUIRED_TOOL_UNAVAILABLE,
    "LLMError": EscalationReason.LLM_REPAIR_EXHAUSTED,
    "RepairExhausted": EscalationReason.LLM_REPAIR_EXHAUSTED,
    "NoRunbookMatch": EscalationReason.NO_RUNBOOK_MATCH,
    "BudgetExceeded": EscalationReason.BUDGET_EXCEEDED,
    "Halted": EscalationReason.HALTED,
    "PreconditionTimeout": EscalationReason.PRECONDITION_TIMEOUT,
    "UnapprovedWrite": EscalationReason.WRITE_FAILED,
    "RunbookViolation": EscalationReason.WRITE_FAILED,
    "ToolArgsInvalid": EscalationReason.WRITE_FAILED,
    "ToolResultInvalid": EscalationReason.WRITE_FAILED,
    "ConditionNotObservable": EscalationReason.VERIFICATION_FAILED,
    # §8 P8: tool-layer faults that survive retry + the circuit breaker, on a write step.
    "ToolTimeout": EscalationReason.WRITE_FAILED,
    "ToolUnavailable": EscalationReason.WRITE_FAILED,
    "ToolRateLimited": EscalationReason.WRITE_FAILED,
    "ToolMalformedResponse": EscalationReason.WRITE_FAILED,
    "CircuitOpen": EscalationReason.REQUIRED_TOOL_UNAVAILABLE,
}


def _ctx(deps: HarnessDeps, state: IncidentState) -> RunCtx:
    plan = state.get("plan") or {}
    approval = (state.get("approval") or {}).get("request") or {}
    return RunCtx(
        run_id=deps.run_cfg.run_id,
        thread_id=deps.run_cfg.thread_id,
        incident_id=deps.run_cfg.incident_id,
        plan_id=str(plan.get("plan_id", "")),
        approval_id=str(approval.get("approval_id", "")),
        runbook_id=str(plan.get("runbook_id", "")),
        state=dict(state),
    )


def escalation_reason(state: IncidentState, min_confidence: float) -> EscalationReason:
    """What to escalate under: the error that just happened, else what state already shows."""
    last_error = state.get("last_error") or {}
    mapped = ERROR_REASONS.get(str(last_error.get("kind")))
    if mapped is not None:
        return mapped

    verification = state.get("verification")
    if verification is not None and not verification.get("passed"):
        return EscalationReason.VERIFICATION_FAILED

    decision = (state.get("approval") or {}).get("decision") or {}
    if decision.get("decision") == "rejected":
        return EscalationReason.APPROVAL_REJECTED

    validation = state.get("validation")
    if validation is not None and not validation.get("ok"):
        return EscalationReason.PLAN_INVALID

    diagnosis = state.get("diagnosis") or {}
    if diagnosis and (
        diagnosis.get("root_cause") == RootCause.UNKNOWN.value
        or float(diagnosis.get("confidence", 0.0)) < min_confidence
    ):
        return EscalationReason.LOW_CONFIDENCE

    return EscalationReason.NO_RUNBOOK_MATCH


def escalate(state: IncidentState, deps: HarnessDeps) -> dict[str, Any]:
    reason = escalation_reason(state, deps.config.run.diagnosis_min_confidence)
    diagnosis = state.get("diagnosis") or {}
    alert = state.get("alert", {})
    last_error = state.get("last_error") or {}

    tried = [str(entry.get("node")) for entry in state.get("job_sheet", [])]
    summary = (
        f"{reason.value}: {alert.get('summary', 'incident')} "
        f"(diagnosis={diagnosis.get('root_cause', 'UNKNOWN')})"
    )
    open_questions = [last_error["message"]] if last_error.get("message") else []
    try:
        packet = EscalationPacket(
            reason=reason,
            summary=summary[:600],
            tried=tried,
            executed_actions=[a for a in state.get("executed_actions", [])],  # type: ignore[misc]
            evidence_refs=[str(e.get("evidence_id")) for e in state.get("evidence", [])],
            open_questions=open_questions,
        )
    except ValidationError as exc:
        # The action list is coerced out of raw state, so a malformed entry would otherwise
        # raise *here* — at the exact moment the run is trying to hand over to a human. The
        # contract is that this node never raises, so drop to a packet that still carries the
        # reason and says what could not be rendered.
        packet = EscalationPacket(
            reason=reason,
            summary=summary[:600],
            tried=tried,
            executed_actions=[],
            evidence_refs=[],
            open_questions=[*open_questions, f"executed actions could not be rendered: {exc}"],
        )

    ctx = _ctx(deps, state)
    # Best effort, both of them: this node's contract is that it never raises, and an
    # unpageable on-call (or an unwritable audit row) must not swallow the escalation itself.
    with suppress(HarnessError):
        deps.executor.notify(
            "page_oncall",
            {
                "severity": str(alert.get("severity", "P2")),
                "summary": summary[:300],
                "incident_id": deps.run_cfg.incident_id,
            },
            ctx,
        )

    with suppress(HarnessError):
        # §9.12.2 makes escalation a span *event* rather than a span of its own, so the
        # carrier for its `roc.event_id` (§9.12.4) is the `node.escalate` span this runs in.
        escalated_event_id = new_event_id("escalated", deps.run_cfg.incident_id)
        telemetry.annotate(**{"roc.event_id": escalated_event_id})
        telemetry.add_event("ESCALATED", reason=reason.value, summary=summary[:300])
        audit.emit(
            deps.conn,
            "escalated",
            {"reason": reason.value, "summary": summary},
            "agent",
            ctx,
            event_id=escalated_event_id,
        )

    budget = dict(state.get("budget") or {})
    budget["tool_calls"] = sum(deps.executor.call_counts.values())
    return {"escalation": packet.model_dump(mode="json"), "budget": budget}


def _timeline(state: IncidentState) -> list[TimelineEntry]:
    entries: list[TimelineEntry] = []
    fallback = datetime.now(UTC)
    for job in state.get("job_sheet", []):
        at_sim = job.get("sim_ts")
        at_wall = job.get("wall_ts")
        entries.append(
            TimelineEntry(
                at_sim=at_sim or fallback,
                at_wall=at_wall or fallback,
                actor="agent",
                event=f"node.{job.get('node')}",
                detail=f"status={job.get('status')} ok={job.get('ok')}",
            )
        )
    return entries


def _models_served(conn: HarnessConn, run_id: str) -> list[str]:
    """Every distinct model id that actually answered a call this run (§9.15.3's AI
    incident form asks "Model Used" — `primary` can silently fall back to `secondary`/
    `local` mid-run, so the model *requested* isn't always the model *served*). Mirrors
    `roc.eval.matrix._models_served`'s query; duplicated rather than imported so `roc.graph`
    doesn't depend on `roc.eval` (I1's module-layering, not just the executor/LLM boundary)."""
    rows = conn.execute(
        "SELECT payload_json FROM audit_events WHERE run_id = ? AND event_type = 'llm_called'",
        (run_id,),
    ).fetchall()
    served: list[str] = []
    for row in rows:
        model = json.loads(row["payload_json"]).get("model_served")
        if model and model not in served:
            served.append(model)
    return served


def _fallback_narrative(
    alert: Alert, diagnosis: dict[str, Any], outcome: str, scenario_title: str
) -> ReportNarrative:
    """Deterministic narrative for when the report LLM call fails (no model text at all)."""
    root_cause = str(diagnosis.get("root_cause", RootCause.UNKNOWN.value))
    return ReportNarrative(
        title=f"{alert.job_id}: {scenario_title}"[:200],
        summary=(
            f"{alert.summary} The incident closed as {outcome} with root cause {root_cause}. "
            "This narrative was generated deterministically by the harness because the report "
            "model call did not return a usable response."
        ),
        root_cause_explanation=str(diagnosis.get("summary", f"Root cause: {root_cause}.")),
        lessons=[],
        prevention=[],
        cert_in_reportable=False,
        cert_in_rationale=(
            "Operational batch failure in a simulated environment with no indication of a "
            "security incident; not reportable under CERT-In rules."
        ),
    )


def _render_markdown(report: IncidentReport) -> str:
    lines = [
        f"# Incident {report.incident_id} — {report.outcome}",
        "",
        f"**{report.narrative.title}**",
        "",
        f"- Severity: {report.severity}",
        f"- Business date: {report.business_date}",
        f"- Root cause: {report.root_cause.value if report.root_cause else 'UNKNOWN'}",
        f"- Runbook: {report.runbook_id or '(none)'}",
        f"- Detected at: {report.detected_at.isoformat()}",
        f"- Closed at: {report.closed_at.isoformat()}",
        f"- Simulated MTTR: {report.sim_mttr_s:.0f}s",
        "",
        "## Summary",
        "",
        report.narrative.summary,
        "",
        "## Root cause",
        "",
        report.narrative.root_cause_explanation,
        "",
        "## Timeline",
        "",
    ]
    lines += [
        f"- `{e.at_sim.isoformat()}` {e.actor} {e.event} — {e.detail}" for e in report.timeline
    ] or ["(no timeline entries)"]
    lines += ["", "## Actions taken", ""]
    lines += [
        f"- `{a.tool}` args={a.args} ok={a.ok} replayed={a.replayed} key={a.idempotency_key}"
        for a in report.actions
    ] or ["(no write actions were executed)"]
    lines += ["", "## Approvals", ""]
    lines += [
        f"- {d.approval_id}: {d.decision} by {d.approver}"
        + (f" — {d.comment}" if d.comment else "")
        for d in report.approvals
    ] or ["(no approval was requested)"]
    lines += ["", "## Verification", ""]
    if report.verification is None:
        lines += ["(verification did not run)"]
    else:
        lines += [f"Overall: {'PASS' if report.verification.passed else 'FAIL'}", ""]
        lines += [
            f"- {c.name}: {'PASS' if c.passed else 'FAIL'} (via `{c.tool}`) expected={c.expected}"
            for c in report.verification.checks
        ]
    if report.escalation is not None:
        lines += [
            "",
            "## Escalation",
            "",
            f"- Reason: {report.escalation.reason.value}",
            f"- Summary: {report.escalation.summary}",
        ]
        lines += [f"- Open question: {q}" for q in report.escalation.open_questions]
    if report.narrative.lessons:
        lines += ["", "## Lessons", ""] + [f"- {x}" for x in report.narrative.lessons]
    if report.narrative.prevention:
        lines += ["", "## Prevention", ""] + [f"- {x}" for x in report.narrative.prevention]
    lines += [
        "",
        "## CERT-In",
        "",
        f"Reportable: {'yes' if report.narrative.cert_in_reportable else 'no'} — "
        f"{report.narrative.cert_in_rationale}",
        "",
        "## AI involvement",
        "",
    ]
    lines += [f"- {k}: {v}" for k, v in sorted(report.ai_involvement.items())]
    lines += ["", "## Healing", "", f"- {report.healing_summary or '(no healing events)'}", ""]
    return "\n".join(lines)


def write_report(state: IncidentState, deps: HarnessDeps) -> dict[str, Any]:
    alert = Alert.model_validate(state["alert"])
    diagnosis = state.get("diagnosis") or {}
    escalation = state.get("escalation")
    outcome: str = "ESCALATED" if escalation is not None else "RESOLVED"
    plan = state.get("plan") or {}
    ctx = _ctx(deps, state)

    prompt_version = deps.run_cfg.prompt_set
    facts: dict[str, Any] = {
        "alert": alert.model_dump(mode="json"),
        "outcome": outcome,
        "plan": plan,
        "executed_actions": list(state.get("executed_actions", [])),
        "verification": state.get("verification"),
        "escalation": escalation,
        # The job sheet is the one unbounded part of the facts block (one entry per node, and
        # a verify loop runs several nodes twice), so it goes in already compacted (§P7.2)
        # rather than letting the context builder trim the facts a report may not lose.
        "job_sheet": job_sheet_text(list(state.get("job_sheet", [])), 600, counter(deps)),
    }
    budget = dict(state.get("budget") or {})
    prompt_versions = dict(state.get("prompt_versions") or {})
    manifest: dict[str, Any] | None = None
    try:
        variables, manifest = build_variables(
            deps,
            "report",
            prompt_version,
            parts={"facts": canonical_json(facts), "diagnosis": canonical_json(diagnosis)},
            raw={"facts": facts, "diagnosis": diagnosis},
        )
        result = deps.llm.structured(
            "report",
            prompt_version,
            variables,
            ReportNarrative,
            oracle_json=(
                oracle_report(deps.scenario, outcome).model_dump(mode="json")  # type: ignore[arg-type]
                if deps.run_cfg.llm_mode == "oracle"
                else None
            ),
            ctx=ctx,
            context_manifest=manifest,
        )
    except HarnessError:
        narrative = _fallback_narrative(alert, diagnosis, outcome, deps.scenario.title)
    else:
        narrative = result.data
        budget["llm_calls"] = budget.get("llm_calls", 0) + result.attempts
        budget["tokens_in"] = budget.get("tokens_in", 0) + result.tokens_in
        budget["tokens_out"] = budget.get("tokens_out", 0) + result.tokens_out
        budget["cost_usd"] = budget.get("cost_usd", 0.0) + result.cost_usd
        prompt_versions["report"] = prompt_version

    closed_at = deps.clock.now()
    decision = (state.get("approval") or {}).get("decision")
    report = IncidentReport.model_validate(
        {
            "incident_id": deps.run_cfg.incident_id,
            "outcome": outcome,
            "severity": alert.severity,
            "business_date": alert.business_date,
            "detected_at": alert.ts,
            "closed_at": closed_at,
            "sim_mttr_s": max(0.0, (closed_at - alert.ts).total_seconds()),
            "root_cause": diagnosis.get("root_cause"),
            "runbook_id": plan.get("runbook_id"),
            "narrative": narrative.model_dump(mode="json"),
            "timeline": [e.model_dump(mode="json") for e in _timeline(state)],
            "actions": list(state.get("executed_actions", [])),
            "approvals": [decision] if decision else [],
            "verification": state.get("verification"),
            "escalation": escalation,
            "healing_summary": dict(
                Counter(str(e.get("type")) for e in state.get("healing_events", []))
            ),
            "ai_involvement": {
                "llm_mode": deps.run_cfg.llm_mode,
                "prompt_set": deps.run_cfg.prompt_set,
                "prompt_versions": prompt_versions,
                "models_served": _models_served(deps.conn, deps.run_cfg.run_id),
                "budget": budget,
                "human_overrides": (
                    0 if not decision or decision.get("approver", "").endswith("@eval") else 1
                ),
            },
        }
    )

    reports_dir = deps.var_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    md_path = reports_dir / f"{report.incident_id}.md"
    json_path = reports_dir / f"{report.incident_id}.json"
    report_event_id = new_event_id("report_written", report.incident_id)

    # §9.12.2's `report.write`: the two files, the `incidents` row and the `report_written`
    # event are one traceable unit (§9.12.4). The narrative LLM call above is deliberately
    # outside it — that is its own `llm.call` span, and it may legitimately fail.
    with telemetry.span(
        "report.write",
        **{
            "roc.event_id": report_event_id,
            "roc.incident_id": report.incident_id,
            "roc.outcome": outcome,
            "roc.report_path": str(md_path),
        },
    ):
        md_path.write_text(_render_markdown(report), encoding="utf-8")
        json_path.write_text(
            json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        deps.conn.execute(
            "UPDATE incidents SET status = ?, root_cause = ?, runbook_id = ?, outcome = ?, "
            "report_path = ?, closed_at = ? WHERE incident_id = ?",
            (
                outcome,
                report.root_cause.value if report.root_cause else None,
                report.runbook_id,
                outcome,
                str(md_path),
                closed_at.isoformat(),
                report.incident_id,
            ),
        )
        deps.conn.commit()

        audit.emit(
            deps.conn,
            "report_written",
            {"incident_id": report.incident_id, "outcome": outcome, "report_path": str(md_path)},
            "agent",
            ctx,
            event_id=report_event_id,
        )

    healing_events = _remember(deps, report, alert, state)

    crash_point("CR5", thread_id=deps.run_cfg.thread_id, var_dir=deps.var_dir)

    return {
        "report": report.model_dump(mode="json"),
        "status": (
            IncidentStatus.RESOLVED if outcome == "RESOLVED" else IncidentStatus.ESCALATED
        ).value,
        "budget": budget,
        "prompt_versions": prompt_versions,
        "healing_events": healing_events,
        **manifests(state, "report", manifest),
    }


def _remember(
    deps: HarnessDeps, report: IncidentReport, alert: Alert, state: IncidentState
) -> list[dict[str, Any]]:
    """P7.5: upsert RESOLVED incidents into long-term memory; escalations stay in SQL only.

    An escalation is a record that nobody found a fix, so recalling it as a "similar past
    incident" would be worse than recalling nothing. The upsert is keyed on `incident_id`, so
    a `write_report` that runs twice (CR5 crashes right after this node) leaves one document.
    Memory is best effort by contract — a finished, written report is never lost over it.
    """
    if report.outcome != "RESOLVED":
        return []
    memory = deps.memory
    if memory is None:
        return [_healing_event(deps, "long-term memory is not available in this run")]
    try:
        memory.upsert(
            report,
            job_id=alert.job_id,
            signals=EvidenceDigest(evidence=list(state.get("evidence", []))).top_error_templates(3),
        )
    except HarnessError as exc:
        return [_healing_event(deps, f"memory upsert failed: {exc}")]
    return []


def _healing_event(deps: HarnessDeps, detail: str) -> dict[str, Any]:
    return {
        "type": HealingEventType.DEGRADED.value,
        "target": "memory",
        "detail": detail,
        "at_sim": deps.clock.now().isoformat(),
    }


def fail(state: IncidentState, deps: HarnessDeps) -> dict[str, Any]:
    failure = dict(state.get("last_error") or {"message": "run failed without a recorded error"})
    with suppress(HarnessError):
        audit.emit(
            deps.conn,
            "run_failed",
            failure,
            "system",
            _ctx(deps, state),
            event_id=new_event_id("run_failed", deps.run_cfg.incident_id),
        )
    return {"failure": failure, "status": IncidentStatus.FAILED.value}
