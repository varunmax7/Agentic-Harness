import json
from typing import Any

import pytest

from conftest import diagnosed_state, record_decision_for  # type: ignore[import-not-found]
from roc.domain.enums import EscalationReason, RootCause
from roc.graph.deps import HarnessDeps
from roc.graph.nodes.approval import approval_gate
from roc.graph.nodes.execute import execute, verify
from roc.graph.nodes.outcome import escalate, escalation_reason, fail, write_report
from roc.graph.nodes.plan import plan

MIN_CONFIDENCE = 0.35


def _resolved_state(deps: HarnessDeps) -> dict[str, Any]:
    """S01 carried all the way to the point `write_report` runs on the happy path."""
    state = diagnosed_state(deps)
    state["plan"] = plan(state, deps)["plan"]  # type: ignore[arg-type]
    record_decision_for(deps, state)
    state.update(approval_gate(state, deps))  # type: ignore[arg-type]
    state.update(execute(state, deps))  # type: ignore[arg-type]
    state.update(verify(state, deps))  # type: ignore[arg-type]
    state["job_sheet"] = [
        {
            "node": "intake",
            "status": "TRIAGING",
            "ok": True,
            "sim_ts": "2026-12-03T02:07:00+05:30",
            "wall_ts": "2026-12-05T00:00:00+00:00",
        }
    ]
    return state


# ------------------------------------------------------------------- escalation reasons


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("RequiredToolUnavailable", EscalationReason.REQUIRED_TOOL_UNAVAILABLE),
        ("LLMError", EscalationReason.LLM_REPAIR_EXHAUSTED),
        ("NoRunbookMatch", EscalationReason.NO_RUNBOOK_MATCH),
        ("BudgetExceeded", EscalationReason.BUDGET_EXCEEDED),
        ("Halted", EscalationReason.HALTED),
        ("PreconditionTimeout", EscalationReason.PRECONDITION_TIMEOUT),
        ("UnapprovedWrite", EscalationReason.WRITE_FAILED),
        ("RunbookViolation", EscalationReason.WRITE_FAILED),
    ],
)
def test_last_error_decides_the_reason(kind: str, expected: EscalationReason) -> None:
    state = {"last_error": {"kind": kind, "message": "boom", "node": "x", "reason": kind}}
    assert escalation_reason(state, MIN_CONFIDENCE) is expected  # type: ignore[arg-type]


def test_failed_verification_is_the_reason_when_no_error_was_raised() -> None:
    state = {"last_error": None, "verification": {"passed": False, "checks": []}}
    assert escalation_reason(state, MIN_CONFIDENCE) is EscalationReason.VERIFICATION_FAILED  # type: ignore[arg-type]


def test_a_rejected_approval_is_the_reason() -> None:
    state = {
        "last_error": None,
        "approval": {"request": {}, "decision": {"decision": "rejected"}},
    }
    assert escalation_reason(state, MIN_CONFIDENCE) is EscalationReason.APPROVAL_REJECTED  # type: ignore[arg-type]


def test_an_invalid_plan_is_the_reason() -> None:
    state = {"last_error": None, "validation": {"ok": False, "errors": ["bad"]}}
    assert escalation_reason(state, MIN_CONFIDENCE) is EscalationReason.PLAN_INVALID  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "diagnosis",
    [
        {"root_cause": RootCause.UNKNOWN.value, "confidence": 0.9},
        {"root_cause": RootCause.DISK_FULL.value, "confidence": 0.1},
    ],
)
def test_an_unusable_diagnosis_is_low_confidence(diagnosis: dict[str, Any]) -> None:
    state = {"last_error": None, "diagnosis": diagnosis}
    assert escalation_reason(state, MIN_CONFIDENCE) is EscalationReason.LOW_CONFIDENCE  # type: ignore[arg-type]


def test_an_error_outranks_the_state_derived_reasons() -> None:
    state = {
        "last_error": {
            "kind": "Halted",
            "message": "halted",
            "node": "execute",
            "reason": "Halted",
        },
        "verification": {"passed": False, "checks": []},
    }
    assert escalation_reason(state, MIN_CONFIDENCE) is EscalationReason.HALTED  # type: ignore[arg-type]


# -------------------------------------------------------------------------- escalate


def test_escalate_builds_a_packet_pages_oncall_and_audits(deps: HarnessDeps) -> None:
    state = diagnosed_state(deps)
    state["last_error"] = {
        "kind": "PreconditionTimeout",
        "message": "file never arrived",
        "node": "execute",
        "reason": "PreconditionTimeout",
    }
    state["job_sheet"] = [{"node": "intake"}, {"node": "execute"}]

    out = escalate(state, deps)  # type: ignore[arg-type]
    packet = out["escalation"]

    assert packet["reason"] == EscalationReason.PRECONDITION_TIMEOUT.value
    assert packet["tried"] == ["intake", "execute"]
    assert packet["evidence_refs"] == ["E1", "E2"]
    assert packet["open_questions"] == ["file never arrived"]

    paged = deps.conn.execute(
        "SELECT payload_json FROM audit_events WHERE event_type = 'tool_called'"
    ).fetchall()
    assert any("page_oncall" in row["payload_json"] for row in paged)
    assert (
        deps.conn.execute(
            "SELECT COUNT(*) AS n FROM audit_events WHERE event_type = 'escalated'"
        ).fetchone()["n"]
        == 1
    )


def test_escalate_survives_a_notify_failure(deps: HarnessDeps, monkeypatch: Any) -> None:
    """Its contract says it never raises: an unpageable on-call must not lose the escalation."""
    from roc.harness.errors import ToolResultInvalid

    def boom(tool: str, args: dict[str, Any], ctx: Any) -> Any:
        raise ToolResultInvalid(tool, "pager is down")

    monkeypatch.setattr(deps.executor, "notify", boom)
    out = escalate(diagnosed_state(deps), deps)  # type: ignore[arg-type]
    assert out["escalation"]["reason"]


# ----------------------------------------------------------------------- write_report


def test_write_report_writes_both_artifacts_and_resolves(deps: HarnessDeps) -> None:
    state = _resolved_state(deps)
    out = write_report(state, deps)  # type: ignore[arg-type]

    assert out["status"] == "RESOLVED"
    report = out["report"]
    assert report["outcome"] == "RESOLVED"
    assert report["root_cause"] == RootCause.LATE_INPUT_FILE.value
    assert report["runbook_id"] == "RB-07"
    assert report["sim_mttr_s"] > 0
    assert [a["tool"] for a in report["actions"]] == ["rerun_job"]
    assert len(report["approvals"]) == 1
    assert report["verification"]["passed"] is True
    assert report["escalation"] is None
    assert report["timeline"]

    md = deps.var_dir / "reports" / f"{report['incident_id']}.md"
    js = deps.var_dir / "reports" / f"{report['incident_id']}.json"
    assert md.exists() and js.exists()
    assert "## Verification" in md.read_text()
    assert json.loads(js.read_text())["incident_id"] == report["incident_id"]


def test_write_report_ai_involvement_lists_every_model_actually_served(
    deps: HarnessDeps,
) -> None:
    """§9.15.3's AI incident form asks "Model Used" — the model actually served (which can
    differ from the one requested, if it fell back) has to be in `ai_involvement`, not just
    in a separate eval-only query (`roc.eval.matrix._models_served`)."""
    from roc.harness.audit import emit
    from roc.harness.context import RunCtx

    ctx = RunCtx(
        run_id=deps.run_cfg.run_id,
        thread_id=deps.run_cfg.thread_id,
        incident_id=deps.run_cfg.incident_id,
        plan_id="",
        approval_id="",
        runbook_id="",
    )
    state = _resolved_state(deps)  # oracle mode: already emits its own real llm_called rows
    emit(deps.conn, "llm_called", {"model_served": "oracle/fallback-vendor"}, "system", ctx)
    emit(deps.conn, "llm_called", {"model_served": "oracle/fallback-vendor"}, "system", ctx)
    out = write_report(state, deps)  # type: ignore[arg-type]

    served = out["report"]["ai_involvement"]["models_served"]
    assert "oracle/fallback-vendor" in served  # a fallback mid-run must show up
    assert served.count("oracle/fallback-vendor") == 1  # deduplicated, not once per call
    assert len(served) >= 2  # the real diagnose/plan/report calls served at least one more


def test_write_report_closes_the_incidents_row(deps: HarnessDeps) -> None:
    state = _resolved_state(deps)
    deps.conn.execute(
        "INSERT OR IGNORE INTO incidents (incident_id, thread_id, scenario_id, status) "
        "VALUES (?, ?, ?, ?)",
        (deps.run_cfg.incident_id, deps.run_cfg.thread_id, deps.run_cfg.scenario_id, "OPEN"),
    )
    write_report(state, deps)  # type: ignore[arg-type]

    row = deps.conn.execute(
        "SELECT status, outcome, root_cause, runbook_id, report_path, closed_at FROM incidents "
        "WHERE incident_id = ?",
        (deps.run_cfg.incident_id,),
    ).fetchone()
    assert row["status"] == "RESOLVED"
    assert row["root_cause"] == RootCause.LATE_INPUT_FILE.value
    assert row["runbook_id"] == "RB-07"
    assert row["report_path"].endswith(".md")
    assert row["closed_at"]


def test_write_report_escalated_outcome_includes_the_packet(deps: HarnessDeps) -> None:
    state = diagnosed_state(deps)
    state["last_error"] = {
        "kind": "NoRunbookMatch",
        "message": "nothing fits",
        "node": "plan",
        "reason": "NoRunbookMatch",
    }
    state.update(escalate(state, deps))  # type: ignore[arg-type]
    state["last_error"] = None
    out = write_report(state, deps)  # type: ignore[arg-type]

    assert out["status"] == "ESCALATED"
    assert out["report"]["escalation"]["reason"] == EscalationReason.NO_RUNBOOK_MATCH.value
    md = (deps.var_dir / "reports" / f"{out['report']['incident_id']}.md").read_text()
    assert "## Escalation" in md


def test_write_report_falls_back_to_a_deterministic_narrative(
    deps: HarnessDeps, monkeypatch: Any
) -> None:
    from roc.harness.llm import LLMError

    state = _resolved_state(deps)  # built before the gateway is broken

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise LLMError("report", "v1", "model is down")

    monkeypatch.setattr(deps.llm, "structured", boom)
    out = write_report(state, deps)  # type: ignore[arg-type]

    assert out["status"] == "RESOLVED"
    assert "deterministically by the harness" in out["report"]["narrative"]["summary"]
    assert "report" not in out["prompt_versions"]


# ------------------------------------------------------------------------------- fail


def test_fail_records_the_error_and_audits(deps: HarnessDeps) -> None:
    state = diagnosed_state(deps)
    state["last_error"] = {
        "kind": "InvalidAlert",
        "message": "alert was malformed",
        "node": "intake",
        "reason": "InvalidAlert",
    }
    out = fail(state, deps)  # type: ignore[arg-type]

    assert out["status"] == "FAILED"
    assert out["failure"]["kind"] == "InvalidAlert"
    assert (
        deps.conn.execute(
            "SELECT COUNT(*) AS n FROM audit_events WHERE event_type = 'run_failed'"
        ).fetchone()["n"]
        == 1
    )


def test_fail_without_a_recorded_error_still_records_a_failure(deps: HarnessDeps) -> None:
    out = fail(diagnosed_state(deps), deps)  # type: ignore[arg-type]
    assert out["status"] == "FAILED"
    assert out["failure"]["message"]


def test_escalate_still_escalates_when_the_action_list_is_malformed(deps: HarnessDeps) -> None:
    """Its contract is "never raises": a packet it cannot fully render must still carry the
    reason to the human, not die on the way."""
    state = diagnosed_state(deps)
    state["last_error"] = {
        "kind": "Halted",
        "message": "halted",
        "node": "execute",
        "reason": "Halted",
    }
    state["executed_actions"] = [{"not": "an executed action"}]

    out = escalate(state, deps)  # type: ignore[arg-type]

    assert out["escalation"]["reason"] == EscalationReason.HALTED.value
    assert out["escalation"]["executed_actions"] == []
    assert any("could not be rendered" in q for q in out["escalation"]["open_questions"])


# ------------------------------------------------------------------- §9.12.2 spans (I11)


def _spans(tmp_path: Any, run_id: str) -> list[dict[str, Any]]:
    from roc.harness import telemetry

    telemetry.flush()
    path = tmp_path / "traces" / f"{run_id}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _trace_to(tmp_path: Any) -> None:
    from roc.harness import telemetry
    from roc.settings import RocSettings

    telemetry.init_tracing(RocSettings(var_dir=tmp_path, tracing="jsonl"))


def test_escalate_stamps_its_event_id_on_the_enclosing_node_span(
    deps: HarnessDeps, tmp_path: Any
) -> None:
    """§9.12.2 makes escalation a span event, so the `escalated` event's `roc.event_id`
    (traceable=1) rides on the `node.escalate` span the graph wrapper opens."""
    from roc.harness import telemetry

    _trace_to(tmp_path)
    state = diagnosed_state(deps)
    state["last_error"] = {"kind": "PreconditionTimeout", "message": "m", "node": "execute"}

    with telemetry.run_span(deps.run_cfg), telemetry.span("node.escalate"):
        escalate(state, deps)  # type: ignore[arg-type]

    row = deps.conn.execute(
        "SELECT event_id FROM audit_events WHERE event_type = 'escalated'"
    ).fetchone()
    node_span = next(
        s for s in _spans(tmp_path, deps.run_cfg.run_id) if s["name"] == "node.escalate"
    )
    assert node_span["attributes"]["roc.event_id"] == row["event_id"]
    assert "ESCALATED" in {ev["name"] for ev in node_span["events"]}


def test_report_write_span_carries_the_report_written_event_id(
    deps: HarnessDeps, tmp_path: Any
) -> None:
    from roc.harness import telemetry

    _trace_to(tmp_path)
    state = _resolved_state(deps)

    with telemetry.run_span(deps.run_cfg):
        out = write_report(state, deps)  # type: ignore[arg-type]

    row = deps.conn.execute(
        "SELECT event_id FROM audit_events WHERE event_type = 'report_written'"
    ).fetchone()
    report_spans = [s for s in _spans(tmp_path, deps.run_cfg.run_id) if s["name"] == "report.write"]
    assert len(report_spans) == 1
    attrs = report_spans[0]["attributes"]
    assert attrs["roc.event_id"] == row["event_id"]
    assert attrs["roc.incident_id"] == out["report"]["incident_id"]
    assert attrs["roc.outcome"] == "RESOLVED"
    assert attrs["roc.report_path"].endswith(f"{out['report']['incident_id']}.md")
