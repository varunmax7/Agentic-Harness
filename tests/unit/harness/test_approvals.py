import json
from datetime import UTC, datetime

import pytest

from roc.domain.approval import ApprovalDecision
from roc.domain.ids import compute_action_hash
from roc.domain.plan import PlanStep, RemediationPlan
from roc.domain.run import RunConfig
from roc.harness.approvals import ApprovalsStore, build_request
from roc.harness.audit import NullAuditCtx
from roc.harness.db import connect
from roc.harness.errors import ApprovalNotFound


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "harness.db")


def make_plan() -> RemediationPlan:
    steps = [
        PlanStep(
            kind="action",
            tool="restart_job",
            args={"job_id": "settlement_batch"},
            rationale="restart after fix",
            index=0,
        ),
        PlanStep(
            kind="check",
            tool="check_status",
            args={},
            rationale="confirm success",
            index=1,
            until={"status": "ok"},
        ),
    ]
    return RemediationPlan(
        plan_id="INC-1-P1",
        attempt=1,
        runbook_id="RB-01",
        steps=steps,
        expected_outcome="job completes",
        rollback="revert config change",
    )


def make_state() -> dict:
    return {
        "incident_id": "INC-1",
        "thread_id": "thr-1",
        "diagnosis_summary": "disk full",
        "evidence_refs": ["ev-1"],
    }


def test_build_request_splits_actions_and_checks():
    plan = make_plan()
    req = build_request(make_state(), plan)
    assert req.approval_id == "APR-INC-1-P1"
    assert len(req.actions) == 1
    assert len(req.checks) == 1
    assert req.actions[0].tool == "restart_job"
    expected_hash = compute_action_hash(
        "INC-1", "INC-1-P1", 0, "restart_job", {"job_id": "settlement_batch"}
    )
    assert req.actions[0].action_hash == expected_hash


def test_build_request_is_pure():
    plan = make_plan()
    state = make_state()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    req1 = build_request(state, plan, requested_at=now)
    req2 = build_request(state, plan, requested_at=now)
    assert req1 == req2


def test_ensure_requested_is_idempotent(conn):
    store = ApprovalsStore(conn)
    req = build_request(make_state(), make_plan())
    ctx = NullAuditCtx(thread_id=req.thread_id, incident_id=req.incident_id)
    store.ensure_requested(req, ctx)
    store.ensure_requested(req, ctx)
    approvals_count = conn.execute(
        "SELECT COUNT(*) c FROM approvals WHERE approval_id = ?", (req.approval_id,)
    ).fetchone()["c"]
    audit_count = conn.execute(
        "SELECT COUNT(*) c FROM audit_events WHERE event_type = 'approval_requested'"
    ).fetchone()["c"]
    assert approvals_count == 1
    assert audit_count == 1


def test_get_decision_none_while_pending(conn):
    store = ApprovalsStore(conn)
    req = build_request(make_state(), make_plan())
    ctx = NullAuditCtx(thread_id=req.thread_id, incident_id=req.incident_id)
    store.ensure_requested(req, ctx)
    assert store.get_decision(req.approval_id) is None


def test_record_decision_is_idempotent(conn):
    store = ApprovalsStore(conn)
    req = build_request(make_state(), make_plan())
    ctx = NullAuditCtx(thread_id=req.thread_id, incident_id=req.incident_id)
    store.ensure_requested(req, ctx)

    first = ApprovalDecision(
        approval_id=req.approval_id,
        decision="approved",
        approver="alice",
        decided_at=datetime.now(UTC),
    )
    out1 = store.record_decision(first, ctx)
    assert out1.decision == "approved"
    assert store.get_decision(req.approval_id).decision == "approved"

    conflicting = ApprovalDecision(
        approval_id=req.approval_id,
        decision="rejected",
        approver="bob",
        decided_at=datetime.now(UTC),
    )
    out2 = store.record_decision(conflicting, ctx)
    assert out2.decision == "approved"
    assert out2.approver == "alice"

    audit_count = conn.execute(
        "SELECT COUNT(*) c FROM audit_events WHERE event_type = 'approval_decision'"
    ).fetchone()["c"]
    assert audit_count == 1


def test_record_decision_unrequested_raises(conn):
    store = ApprovalsStore(conn)
    ctx = NullAuditCtx()
    decision = ApprovalDecision(
        approval_id="APR-missing",
        decision="approved",
        approver="alice",
        decided_at=datetime.now(UTC),
    )
    with pytest.raises(ApprovalNotFound):
        store.record_decision(decision, ctx)


def test_is_approved_binds_to_action_hash(conn):
    store = ApprovalsStore(conn)
    req = build_request(make_state(), make_plan())
    ctx = NullAuditCtx(thread_id=req.thread_id, incident_id=req.incident_id)
    store.ensure_requested(req, ctx)
    decision = ApprovalDecision(
        approval_id=req.approval_id,
        decision="approved",
        approver="alice",
        decided_at=datetime.now(UTC),
    )
    store.record_decision(decision, ctx)

    assert store.is_approved(req.approval_id, req.actions[0].action_hash) is True
    assert store.is_approved(req.approval_id, "changed-hash-not-approved") is False


def test_is_approved_false_while_pending(conn):
    store = ApprovalsStore(conn)
    req = build_request(make_state(), make_plan())
    ctx = NullAuditCtx(thread_id=req.thread_id, incident_id=req.incident_id)
    store.ensure_requested(req, ctx)
    assert store.is_approved(req.approval_id, req.actions[0].action_hash) is False


def test_pending_for_returns_latest_pending_then_none_after_decision(conn):
    store = ApprovalsStore(conn)
    req = build_request(make_state(), make_plan())
    ctx = NullAuditCtx(thread_id=req.thread_id, incident_id=req.incident_id)
    store.ensure_requested(req, ctx)

    found = store.pending_for(req.thread_id)
    assert found is not None
    assert found.approval_id == req.approval_id

    decision = ApprovalDecision(
        approval_id=req.approval_id,
        decision="approved",
        approver="alice",
        decided_at=datetime.now(UTC),
    )
    store.record_decision(decision, ctx)
    assert store.pending_for(req.thread_id) is None


# ---------------------------------------------------------------- §9.12.2 spans (I11)


def _spans(traces_dir, run_id: str) -> list[dict]:
    from roc.harness import telemetry

    telemetry.flush()
    path = traces_dir / f"{run_id}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _run_cfg(run_id: str) -> RunConfig:
    """Enough of a RunConfig for `run_span` — which is what stamps `roc.run_id` on the child
    spans, and so what decides which `traces/<run_id>.jsonl` they are written to."""
    return RunConfig(
        run_id=run_id,
        thread_id="thr-1",
        incident_id="INC-1",
        scenario_id="S01",
        fault_profile="none",
        healing=False,
        prompt_set="v1",
        approver="auto",
        seed=1,
        llm_mode="oracle",
        config_hash="test",
        git_sha="test",
        created_at=datetime.now(UTC),
    )


def test_request_and_decision_spans_carry_their_audit_event_ids(conn, tmp_path):
    """§9.12.4: the `approval_requested`/`approval_decision` rows are `traceable=1`, so each
    needs a span carrying the same `roc.event_id` or the run is not fully traced."""
    from roc.harness import telemetry
    from roc.settings import RocSettings

    telemetry.init_tracing(RocSettings(var_dir=tmp_path, tracing="jsonl"))
    store = ApprovalsStore(conn)
    req = build_request(make_state(), make_plan())
    ctx = NullAuditCtx(run_id="run-apr", thread_id=req.thread_id, incident_id=req.incident_id)

    with telemetry.run_span(_run_cfg("run-apr")):
        store.ensure_requested(req, ctx)
        store.record_decision(
            ApprovalDecision(
                approval_id=req.approval_id,
                decision="approved",
                approver="alice",
                decided_at=datetime.now(UTC),
            ),
            ctx,
        )

    spans = {s["name"]: s["attributes"] for s in _spans(tmp_path / "traces", "run-apr")}
    rows = {
        row["event_type"]: row["event_id"]
        for row in conn.execute(
            "SELECT event_type, event_id FROM audit_events WHERE traceable = 1"
        ).fetchall()
    }

    assert spans["approval.request"]["roc.event_id"] == rows["approval_requested"]
    assert spans["approval.request"]["roc.approval_id"] == req.approval_id
    assert spans["approval.request"]["roc.actions"] == len(req.actions)

    assert spans["approval.decision"]["roc.event_id"] == rows["approval_decision"]
    assert spans["approval.decision"]["roc.decision"] == "approved"
    assert spans["approval.decision"]["roc.approver"] == "alice"
    assert spans["approval.decision"]["roc.replayed"] is False


def test_a_second_decision_is_traced_as_a_replay(conn, tmp_path):
    """I9: the second call records nothing. Its span still carries the event_id of the
    decision it returns — and says the decision was already there."""
    from roc.harness import telemetry
    from roc.settings import RocSettings

    telemetry.init_tracing(RocSettings(var_dir=tmp_path, tracing="jsonl"))
    store = ApprovalsStore(conn)
    req = build_request(make_state(), make_plan())
    ctx = NullAuditCtx(run_id="run-apr2", thread_id=req.thread_id, incident_id=req.incident_id)
    store.ensure_requested(req, ctx)

    def decide(approver: str) -> None:
        store.record_decision(
            ApprovalDecision(
                approval_id=req.approval_id,
                decision="approved",
                approver=approver,
                decided_at=datetime.now(UTC),
            ),
            ctx,
        )

    with telemetry.run_span(_run_cfg("run-apr2")):
        decide("alice")
        decide("bob")

    decision_spans = [
        s for s in _spans(tmp_path / "traces", "run-apr2") if s["name"] == "approval.decision"
    ]
    assert [s["attributes"]["roc.replayed"] for s in decision_spans] == [False, True]
    assert {s["attributes"]["roc.approver"] for s in decision_spans} == {"alice"}
    assert len({s["attributes"]["roc.event_id"] for s in decision_spans}) == 1
    decisions = conn.execute(
        "SELECT COUNT(*) c FROM audit_events WHERE event_type = 'approval_decision'"
    ).fetchone()["c"]
    assert decisions == 1
