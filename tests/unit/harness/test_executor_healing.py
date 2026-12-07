"""P8: fault injection + retry + circuit breaker, wired through `ToolExecutor`."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from test_executor import (
    CountingRunner,
    FakeRegistry,
    FakeSpec,
    NoOpRunbookGuard,
)

from roc.config import BreakerSpec, RetryPolicySpec, RetrySpec
from roc.domain.enums import FaultType, ToolKind
from roc.harness.context import RunCtx
from roc.harness.errors import (
    CircuitOpen,
    RequiredToolUnavailable,
    ToolTimeout,
)
from roc.harness.executor import ToolExecutor
from roc.mockenv.faults import FaultDecision

RETRY_CFG = RetrySpec(
    read=RetryPolicySpec(max_attempts=5, base_delay_s=0.1, max_delay_s=1.0, deadline_s=60),
    write=RetryPolicySpec(max_attempts=4, base_delay_s=0.1, max_delay_s=1.0, deadline_s=60),
)
BREAKER_CFG = BreakerSpec(failure_threshold=3, cooldown_s=60, required_tool_max_wait_s=120)


class FakeClock:
    def __init__(self) -> None:
        self._now = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> datetime:
        self._now += timedelta(seconds=seconds)
        return self._now

    def sleep(self, seconds: float) -> datetime:
        return self.advance(seconds)


@dataclass
class ScriptedFaultInjector:
    """Returns one `FaultDecision` per `decide_tool` call, from a fixed script; repeats the
    last entry once exhausted (mirrors a sustained condition)."""

    script: list[FaultDecision] = field(default_factory=list)
    calls: list[int] = field(default_factory=list)

    def decide_tool(self, *, run_key: str, tool: str, kind: Any, call_index: int) -> FaultDecision:
        del run_key, tool, kind
        self.calls.append(call_index)
        if not self.script:
            return FaultDecision(fault=None)
        index = min(call_index, len(self.script) - 1)
        return self.script[index]


@pytest.fixture
def conn(tmp_path):
    from roc.harness.db import connect

    return connect(tmp_path / "harness.db")


def make_healing_executor(conn, tmp_path, *, script, runner=None, healing_enabled=True):
    from roc.harness.action_log import ActionLog
    from roc.harness.approvals import ApprovalsStore

    registry = FakeRegistry(
        [
            FakeSpec(name="fetch_logs", kind=ToolKind.READ, timeout_s=10.0),
            FakeSpec(name="restart_job", kind=ToolKind.WRITE, timeout_s=30.0),
        ]
    )
    fault_injector = ScriptedFaultInjector(script=script)
    clock = FakeClock()
    executor = ToolExecutor(
        conn=conn,
        registry=registry,
        runner=runner or CountingRunner(),
        approvals=ApprovalsStore(conn),
        action_log=ActionLog(conn),
        runbooks=NoOpRunbookGuard(),
        var_dir=tmp_path,
        fault_injector=fault_injector,
        run_key="S01|r0",
        clock=clock,
        retry_cfg=RETRY_CFG,
        breaker_cfg=BREAKER_CFG,
        healing_enabled=healing_enabled,
    )
    return executor, fault_injector, clock


def _ctx() -> RunCtx:
    return RunCtx(
        run_id="run-1",
        thread_id="thr-1",
        incident_id="INC-1",
        plan_id="INC-1-P1",
        approval_id="APR-INC-1-P1",
        runbook_id="RB-01",
    )


def test_retryable_fault_then_success_with_two_entry_script(conn, tmp_path):
    executor, _fi, _clock = make_healing_executor(
        conn,
        tmp_path,
        script=[FaultDecision(fault=FaultType.TIMEOUT), FaultDecision(fault=None)],
    )
    result = executor.call_read("fetch_logs", {"job_id": "x"}, _ctx())
    assert result == {"ok": True, "job_id": "x"}
    assert executor.last_call_attempts == 2


def test_malformed_payload_fault_is_retryable(conn, tmp_path):
    executor, _fi, _clock = make_healing_executor(
        conn,
        tmp_path,
        script=[FaultDecision(fault=FaultType.MALFORMED_PAYLOAD), FaultDecision(fault=None)],
    )
    result = executor.call_read("fetch_logs", {"job_id": "x"}, _ctx())
    assert result == {"ok": True, "job_id": "x"}
    assert executor.last_call_attempts == 2


def test_non_retryable_breaker_open_degrades_optional_read(conn, tmp_path):
    executor, _fi, _clock = make_healing_executor(
        conn, tmp_path, script=[FaultDecision(fault=FaultType.TRANSIENT_5XX)]
    )
    # Every attempt fails the same way -> breaker opens after failure_threshold attempts,
    # then the *same* logical call keeps retrying (tenacity sees CircuitOpen as non-retryable
    # and reraises immediately) -> an optional caller sees CircuitOpen, not the underlying fault.
    with pytest.raises(CircuitOpen):
        executor.call_read("fetch_logs", {"job_id": "x"}, _ctx(), required=False)


def test_required_read_waits_for_half_open_then_succeeds(conn, tmp_path):
    runner = CountingRunner()
    executor, fault_injector, clock = make_healing_executor(
        conn, tmp_path, script=[FaultDecision(fault=FaultType.TRANSIENT_5XX)], runner=runner
    )
    # Make the breaker open deterministically: once open, redirect the script to NO_FAULT so
    # the half-open probe (reached only after the required-wait loop advances sim time past
    # cooldown_s) succeeds.
    with pytest.raises(CircuitOpen):
        executor.call_read("fetch_logs", {"job_id": "x"}, _ctx(), required=False)
    fault_injector.script = [FaultDecision(fault=None)]

    result = executor.call_read("fetch_logs", {"job_id": "x"}, _ctx(), required=True)
    assert result == {"ok": True, "job_id": "x"}
    assert clock.now() >= datetime(2026, 1, 1, tzinfo=UTC) + timedelta(
        seconds=BREAKER_CFG.cooldown_s
    )


def test_required_read_escalates_once_wait_budget_is_exhausted(conn, tmp_path):
    executor, _fi, _clock = make_healing_executor(
        conn, tmp_path, script=[FaultDecision(fault=FaultType.TRANSIENT_5XX)]
    )
    with pytest.raises(CircuitOpen):
        executor.call_read("fetch_logs", {"job_id": "x"}, _ctx(), required=False)
    with pytest.raises(RequiredToolUnavailable):
        executor.call_read("fetch_logs", {"job_id": "x"}, _ctx(), required=True)


def test_healing_disabled_means_single_attempt_no_retry(conn, tmp_path):
    executor, _fi, _clock = make_healing_executor(
        conn,
        tmp_path,
        script=[FaultDecision(fault=FaultType.TIMEOUT), FaultDecision(fault=None)],
        healing_enabled=False,
    )
    with pytest.raises(ToolTimeout):
        executor.call_read("fetch_logs", {"job_id": "x"}, _ctx())
    assert executor.breaker is None


def test_write_timeout_after_commit_calls_the_real_tool_before_raising_then_retries(conn, tmp_path):
    """§9.6.3: WRITE_TIMEOUT_AFTER_COMMIT applies the real effect *before* raising, and the
    retry reuses the same idempotency key. `ToolExecutor` doesn't itself decide whether a
    retried write is a no-op replay -- that's `World.apply_write`'s job (tested in
    `tests/testbed/test_idempotency.py`); here, the fake runner, verify the call shape: the
    runner is invoked once per attempt, each time with the same idempotency key."""
    from roc.domain.approval import ApprovalDecision
    from roc.domain.plan import PlanStep, RemediationPlan
    from roc.harness.approvals import ApprovalsStore, build_request

    runner = CountingRunner()
    executor, _fi, _clock = make_healing_executor(
        conn,
        tmp_path,
        script=[
            FaultDecision(fault=FaultType.WRITE_TIMEOUT_AFTER_COMMIT),
            FaultDecision(fault=None),
        ],
        runner=runner,
    )
    plan = RemediationPlan(
        plan_id="INC-1-P1",
        attempt=1,
        runbook_id="RB-01",
        steps=[
            PlanStep(
                kind="action", tool="restart_job", args={"job_id": "x"}, rationale="r", index=0
            )
        ],
        expected_outcome="ok",
        rollback="revert",
    )
    state = {"incident_id": "INC-1", "thread_id": "thr-1"}
    store = ApprovalsStore(conn)
    req = build_request(state, plan)
    ctx = RunCtx(
        run_id="run-1",
        thread_id=req.thread_id,
        incident_id=req.incident_id,
        plan_id=req.plan_id,
        approval_id=req.approval_id,
        runbook_id=req.runbook_id,
        state=state,
    )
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

    action = executor.execute_write(plan.steps[0], ctx)
    assert action.ok is True
    assert action.attempts == 2
    assert len(runner.calls) == 2
    first_key = runner.calls[0][1]["idempotency_key"]
    second_key = runner.calls[1][1]["idempotency_key"]
    assert first_key == second_key == action.idempotency_key
