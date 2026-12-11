import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from pydantic import BaseModel

from roc.domain.approval import ApprovalDecision
from roc.domain.enums import ToolKind
from roc.domain.plan import PlanStep, RemediationPlan
from roc.harness.action_log import ActionLog
from roc.harness.approvals import ApprovalsStore, build_request
from roc.harness.context import RunCtx
from roc.harness.db import connect
from roc.harness.errors import Halted, UnapprovedWrite
from roc.harness.executor import ToolExecutor
from roc.harness.telemetry import init_tracing
from roc.settings import RocSettings


class ArgsModel(BaseModel):
    job_id: str


class ResultModel(BaseModel):
    ok: bool
    job_id: str


@dataclass
class FakeSpec:
    name: str
    kind: ToolKind
    args_model: type[BaseModel] = ArgsModel
    result_model: type[BaseModel] = ResultModel
    idempotent: bool = True
    sim_latency_ms: int = 0
    timeout_s: float = 5.0


class FakeRegistry:
    def __init__(self, specs: list[FakeSpec]) -> None:
        self._specs = {s.name: s for s in specs}

    def get(self, name: str) -> FakeSpec:
        return self._specs[name]


@dataclass
class CountingRunner:
    calls: list[tuple[str, dict]] = field(default_factory=list)

    def __call__(self, spec: FakeSpec, args: dict, ctx: RunCtx) -> dict:
        self.calls.append((spec.name, dict(args)))
        return {"ok": True, "job_id": args.get("job_id", "")}


class NoOpRunbookGuard:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def assert_step_allowed(self, runbook_id, step, state) -> None:
        self.calls.append((runbook_id, step.tool, dict(state)))


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "harness.db")


def make_executor(conn, tmp_path, runner=None, runbooks=None):
    registry = FakeRegistry(
        [
            FakeSpec(name="fetch_logs", kind=ToolKind.READ),
            FakeSpec(name="restart_job", kind=ToolKind.WRITE),
            FakeSpec(name="send_alert", kind=ToolKind.NOTIFY),
        ]
    )
    return ToolExecutor(
        conn=conn,
        registry=registry,
        runner=runner or CountingRunner(),
        approvals=ApprovalsStore(conn),
        action_log=ActionLog(conn),
        runbooks=runbooks or NoOpRunbookGuard(),
        var_dir=tmp_path,
    )


def make_approved_write(conn, tmp_path):
    """Returns (executor, step, ctx) for a write that has already been approved."""
    plan = RemediationPlan(
        plan_id="INC-1-P1",
        attempt=1,
        runbook_id="RB-01",
        steps=[
            PlanStep(
                kind="action",
                tool="restart_job",
                args={"job_id": "settlement_batch"},
                rationale="restart",
                index=0,
            )
        ],
        expected_outcome="job completes",
        rollback="revert",
    )
    state = {"incident_id": "INC-1", "thread_id": "thr-1"}
    store = ApprovalsStore(conn)
    req = build_request(state, plan)
    ctx_ids = RunCtx(
        run_id="run-1",
        thread_id=req.thread_id,
        incident_id=req.incident_id,
        plan_id=req.plan_id,
        approval_id=req.approval_id,
        runbook_id=req.runbook_id,
        state=state,
    )
    store.ensure_requested(req, ctx_ids)
    decision = ApprovalDecision(
        approval_id=req.approval_id,
        decision="approved",
        approver="alice",
        decided_at=datetime.now(UTC),
    )
    store.record_decision(decision, ctx_ids)
    executor = make_executor(conn, tmp_path)
    return executor, plan.steps[0], ctx_ids


def test_call_read_returns_result_and_emits_tool_called(conn, tmp_path):
    executor = make_executor(conn, tmp_path)
    ctx = RunCtx(
        run_id="run-1",
        thread_id="thr-1",
        incident_id="INC-1",
        plan_id="INC-1-P1",
        approval_id="APR-INC-1-P1",
        runbook_id="RB-01",
    )
    result = executor.call_read("fetch_logs", {"job_id": "x"}, ctx)
    assert result == {"ok": True, "job_id": "x"}
    count = conn.execute(
        "SELECT COUNT(*) c FROM audit_events WHERE event_type = 'tool_called'"
    ).fetchone()["c"]
    assert count == 1


def test_notify_emits_tool_called_and_no_approval_needed(conn, tmp_path):
    executor = make_executor(conn, tmp_path)
    ctx = RunCtx(
        run_id="run-1",
        thread_id="thr-1",
        incident_id="INC-1",
        plan_id="INC-1-P1",
        approval_id="APR-INC-1-P1",
        runbook_id="RB-01",
    )
    result = executor.notify("send_alert", {"job_id": "x"}, ctx)
    assert result["ok"] is True
    count = conn.execute(
        "SELECT COUNT(*) c FROM audit_events WHERE event_type = 'tool_called'"
    ).fetchone()["c"]
    assert count == 1


def test_execute_write_blocked_without_approval(conn, tmp_path):
    executor = make_executor(conn, tmp_path)
    step = PlanStep(kind="action", tool="restart_job", args={"job_id": "x"}, rationale="r", index=0)
    ctx = RunCtx(
        run_id="run-1",
        thread_id="thr-1",
        incident_id="INC-1",
        plan_id="INC-1-P1",
        approval_id="APR-INC-1-P1",
        runbook_id="RB-01",
    )
    with pytest.raises(UnapprovedWrite):
        executor.execute_write(step, ctx)

    side_effects = conn.execute("SELECT COUNT(*) c FROM action_log").fetchone()["c"]
    assert side_effects == 0
    blocked = conn.execute(
        "SELECT COUNT(*) c FROM audit_events WHERE event_type = 'write_blocked_unapproved'"
    ).fetchone()["c"]
    assert blocked == 1


def test_execute_write_approved_succeeds_exactly_once(conn, tmp_path):
    executor, step, ctx = make_approved_write(conn, tmp_path)
    action = executor.execute_write(step, ctx)
    assert action.ok is True
    assert action.replayed is False
    assert action.result == {"ok": True, "job_id": "settlement_batch"}

    side_effects = conn.execute("SELECT COUNT(*) c FROM action_log").fetchone()["c"]
    assert side_effects == 1


def test_execute_write_replay_does_not_call_tool_again(conn, tmp_path):
    runner = CountingRunner()
    executor, step, ctx = make_approved_write(conn, tmp_path)
    executor.runner = runner

    first = executor.execute_write(step, ctx)
    second = executor.execute_write(step, ctx)

    assert first.replayed is False
    assert second.replayed is True
    assert second.result == first.result
    assert len(runner.calls) == 1

    side_effects = conn.execute("SELECT COUNT(*) c FROM action_log").fetchone()["c"]
    assert side_effects == 1


def test_execute_write_respects_halt(conn, tmp_path):
    (tmp_path / "HALT").write_text("halted for maintenance")
    executor, step, ctx = make_approved_write(conn, tmp_path)
    executor.var_dir = tmp_path
    with pytest.raises(Halted):
        executor.execute_write(step, ctx)


def test_execute_write_checks_runbook_guard(conn, tmp_path):
    guard = NoOpRunbookGuard()
    executor, step, ctx = make_approved_write(conn, tmp_path)
    executor.runbooks = guard
    executor.execute_write(step, ctx)
    assert guard.calls == [(ctx.runbook_id, step.tool, dict(ctx.state))]


def test_tool_call_span_count_matches_tool_called_audit_events(conn, tmp_path):
    from roc.domain.run import RunConfig
    from roc.harness import telemetry

    init_tracing(RocSettings(var_dir=tmp_path, tracing="jsonl"))
    executor = make_executor(conn, tmp_path)
    ctx = RunCtx(
        run_id="run-trace",
        thread_id="thr-1",
        incident_id="INC-1",
        plan_id="INC-1-P1",
        approval_id="APR-INC-1-P1",
        runbook_id="RB-01",
    )
    run_cfg = RunConfig(
        run_id=ctx.run_id,
        thread_id=ctx.thread_id,
        incident_id=ctx.incident_id,
        scenario_id="S01",
        fault_profile="none",
        healing=False,
        prompt_set="v1",
        approver="auto",
        seed=1,
        llm_mode="mock",
        config_hash="hash",
        git_sha="sha",
        created_at=datetime.now(UTC),
    )
    with telemetry.run_span(run_cfg):
        executor.call_read("fetch_logs", {"job_id": "a"}, ctx)
        executor.call_read("fetch_logs", {"job_id": "b"}, ctx)
        executor.notify("send_alert", {"job_id": "c"}, ctx)

    telemetry.flush()

    trace_file = tmp_path / "traces" / "run-trace.jsonl"
    spans = [json.loads(line) for line in trace_file.read_text().splitlines()]
    tool_call_spans = [s for s in spans if s["name"] == "tool.call"]

    tool_called_events = conn.execute(
        "SELECT COUNT(*) c FROM audit_events WHERE event_type = 'tool_called'"
    ).fetchone()["c"]

    assert len(tool_call_spans) == tool_called_events == 3

    # §9.12.2: tool.call spans carry roc.event_id/roc.outcome/roc.attempts/roc.sim_latency_ms,
    # and roc.event_id correlates 1:1 with the tool_called audit row's event_id.
    audit_event_ids = {
        row["event_id"]
        for row in conn.execute(
            "SELECT event_id FROM audit_events WHERE event_type = 'tool_called'"
        ).fetchall()
    }
    for sp in tool_call_spans:
        assert sp["attributes"]["roc.outcome"] == "ok"
        assert sp["attributes"]["roc.attempts"] == 1
        assert sp["attributes"]["roc.sim_latency_ms"] == 0
        assert sp["attributes"]["roc.event_id"] in audit_event_ids


def test_call_counts_track_budget_usage_per_kind(conn, tmp_path):
    executor = make_executor(conn, tmp_path)
    ctx = RunCtx(
        run_id="run-1",
        thread_id="thr-1",
        incident_id="INC-1",
        plan_id="INC-1-P1",
        approval_id="APR-INC-1-P1",
        runbook_id="RB-01",
    )
    assert executor.call_counts == {ToolKind.READ: 0, ToolKind.WRITE: 0, ToolKind.NOTIFY: 0}

    executor.call_read("fetch_logs", {"job_id": "a"}, ctx)
    executor.call_read("fetch_logs", {"job_id": "b"}, ctx)
    executor.notify("send_alert", {"job_id": "c"}, ctx)

    assert executor.call_counts == {ToolKind.READ: 2, ToolKind.WRITE: 0, ToolKind.NOTIFY: 1}

    executor2, step, write_ctx = make_approved_write(conn, tmp_path)
    executor2.execute_write(step, write_ctx)
    assert executor2.call_counts[ToolKind.WRITE] == 1


def _run_cfg_for(ctx: RunCtx):
    from roc.domain.run import RunConfig

    return RunConfig(
        run_id=str(ctx.run_id),
        thread_id=str(ctx.thread_id),
        incident_id=str(ctx.incident_id),
        scenario_id="S01",
        fault_profile="none",
        healing=False,
        prompt_set="v1",
        approver="auto",
        seed=1,
        llm_mode="mock",
        config_hash="hash",
        git_sha="sha",
        created_at=datetime.now(UTC),
    )


def _spans(tmp_path, run_id: str) -> list[dict]:
    from roc.harness import telemetry

    telemetry.flush()
    path = tmp_path / "traces" / f"{run_id}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_action_execute_span_carries_the_action_succeeded_event_id(conn, tmp_path):
    """§9.12.2/§9.12.4: `action_succeeded` is `traceable=1`, so the `action.execute` span has
    to carry its event_id — and the replay of the same write has to say it replayed."""
    from roc.harness import telemetry

    init_tracing(RocSettings(var_dir=tmp_path, tracing="jsonl"))
    executor, step, ctx = make_approved_write(conn, tmp_path)

    with telemetry.run_span(_run_cfg_for(ctx)):
        first = executor.execute_write(step, ctx)
        second = executor.execute_write(step, ctx)

    action_spans = [s for s in _spans(tmp_path, str(ctx.run_id)) if s["name"] == "action.execute"]
    assert len(action_spans) == 2
    succeeded = conn.execute(
        "SELECT event_id FROM audit_events WHERE event_type = 'action_succeeded'"
    ).fetchall()
    assert len(succeeded) == 1, "one write, one action_succeeded event (I3)"

    assert action_spans[0]["attributes"]["roc.event_id"] == succeeded[0]["event_id"]
    assert action_spans[0]["attributes"]["roc.idempotency_key"] == first.idempotency_key
    assert action_spans[0]["attributes"]["roc.replayed"] is False
    assert action_spans[0]["attributes"]["roc.tool"] == step.tool
    # The replay emits no audit event of its own, so it carries no event_id to match.
    assert action_spans[1]["attributes"]["roc.replayed"] is True
    assert "roc.event_id" not in action_spans[1]["attributes"]
    assert second.replayed is True


def test_action_execute_span_carries_the_write_blocked_event_id(conn, tmp_path):
    """A refused write (I2) emits `write_blocked_unapproved`, which is traceable too."""
    from roc.harness import telemetry

    init_tracing(RocSettings(var_dir=tmp_path, tracing="jsonl"))
    executor = make_executor(conn, tmp_path)
    step = PlanStep(kind="action", tool="restart_job", args={"job_id": "x"}, rationale="r", index=0)
    ctx = RunCtx(
        run_id="run-blocked",
        thread_id="thr-1",
        incident_id="INC-1",
        plan_id="INC-1-P1",
        approval_id="APR-INC-1-P1",
        runbook_id="RB-01",
    )

    with telemetry.run_span(_run_cfg_for(ctx)), pytest.raises(UnapprovedWrite):
        executor.execute_write(step, ctx)

    action_spans = [s for s in _spans(tmp_path, "run-blocked") if s["name"] == "action.execute"]
    blocked = conn.execute(
        "SELECT event_id FROM audit_events WHERE event_type = 'write_blocked_unapproved'"
    ).fetchall()
    assert len(action_spans) == len(blocked) == 1
    assert action_spans[0]["attributes"]["roc.event_id"] == blocked[0]["event_id"]
    assert action_spans[0]["status"] == "ERROR", "a refused write is an error on its span"
