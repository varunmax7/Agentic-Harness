"""The guarded ToolExecutor (implementation.md §9.8.4) — invariants I1, I2, I3, I13.

I1: this is the only module through which tools are called anywhere in roc. Every call —
read, write, or notify — gets one `tool.call` span (wrapping one `tool.attempt` span per
attempt) and one `tool_called` audit event on success. Writes are additionally gated by
approval binding, wrapped in an `action.execute` span (§9.12.2) carrying the event_id of the
traceable audit event the attempt emits, and tracked in the action log for idempotent replay.

Self-healing (P8, §9.11.1's "tool" layer): per attempt, `self.fault_injector.decide_tool` (§9.6)
may inject a fault; retryable faults (`ToolTimeout`/`ToolUnavailable`/`ToolRateLimited`/
`ToolMalformedResponse`) go through `roc.harness.healing.retry`'s deterministic back-off, and
`roc.harness.healing.breaker.CircuitBreaker` opens per (run, tool) after too many consecutive
failures. A required call (writes, and reads the caller marks `required=True`) waits on sim
time for a half-open probe instead of failing fast; everything else degrades by raising
`CircuitOpen` straight to the caller. All of this is a no-op — single attempt, no breaker —
when `healing_enabled` is false or no `fault_injector` was supplied (§9.11.7, and every pre-P8
unit test that constructs a bare `ToolExecutor`).
"""

from collections.abc import Callable
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError
from tenacity import RetryCallState

from roc.config import BreakerSpec, RetrySpec
from roc.domain.enums import FaultType, HealingEventType, ToolKind
from roc.domain.execution import ExecutedAction
from roc.domain.ids import compute_action_hash, compute_idempotency_key, new_event_id
from roc.domain.plan import PlanStep
from roc.harness import audit, telemetry
from roc.harness.action_log import ActionLog
from roc.harness.approvals import ApprovalsStore
from roc.harness.context import RunCtx
from roc.harness.db import HarnessConn
from roc.harness.errors import (
    CircuitOpen,
    Halted,
    RequiredToolUnavailable,
    ToolArgsInvalid,
    ToolMalformedResponse,
    ToolRateLimited,
    ToolResultInvalid,
    ToolTimeout,
    ToolUnavailable,
    UnapprovedWrite,
)
from roc.harness.healing.breaker import CircuitBreaker
from roc.harness.healing.retry import build_retrying
from roc.harness.registry import RunbookGuard, ToolRegistryProtocol, ToolRunner, ToolSpecProtocol
from roc.mockenv.faults import NO_FAULT, FaultDecision, FaultInjector
from roc.runtime.crash import crash_point


class ClockProtocol(Protocol):
    def now(self) -> datetime: ...

    def advance(self, seconds: float) -> datetime: ...

    def sleep(self, seconds: float) -> datetime: ...


class ToolExecutor:
    def __init__(
        self,
        conn: HarnessConn,
        registry: ToolRegistryProtocol,
        runner: ToolRunner,
        approvals: ApprovalsStore,
        action_log: ActionLog,
        runbooks: RunbookGuard,
        var_dir: Path,
        *,
        fault_injector: FaultInjector | None = None,
        run_key: str = "",
        next_call_index: Callable[[str], int] | None = None,
        clock: ClockProtocol | None = None,
        retry_cfg: RetrySpec | None = None,
        breaker_cfg: BreakerSpec | None = None,
        healing_enabled: bool = False,
    ) -> None:
        self.conn = conn
        self.registry = registry
        self.runner = runner
        self.approvals = approvals
        self.action_log = action_log
        self.runbooks = runbooks
        self.var_dir = var_dir
        self.call_counts: dict[ToolKind, int] = {
            ToolKind.READ: 0,
            ToolKind.WRITE: 0,
            ToolKind.NOTIFY: 0,
        }
        self.fault_injector = fault_injector
        self.run_key = run_key
        self._next_call_index = next_call_index
        self._local_call_indices: dict[str, int] = {}
        self.clock = clock
        self.retry_cfg = retry_cfg
        self.breaker_cfg = breaker_cfg
        self.healing_enabled = bool(
            healing_enabled
            and fault_injector is not None
            and clock is not None
            and retry_cfg is not None
            and breaker_cfg is not None
        )
        self.healing_events: list[dict[str, Any]] = []
        self.last_call_attempts: int = 0
        self.breaker: CircuitBreaker | None = (
            CircuitBreaker(breaker_cfg, clock, self._on_breaker_transition)
            if self.healing_enabled and breaker_cfg is not None and clock is not None
            else None
        )

    # -- healing events ------------------------------------------------------

    def drain_healing_events(self) -> list[dict[str, Any]]:
        events, self.healing_events = self.healing_events, []
        return events

    def _record_healing_event(
        self, event_type: HealingEventType, target: str, detail: str, ctx: RunCtx | None = None
    ) -> None:
        self.healing_events.append({"type": event_type.value, "target": target, "detail": detail})
        telemetry.add_event(event_type.value, target=target, detail=detail)
        if ctx is not None:
            with suppress(Exception):  # pragma: no cover - audit must never break a run
                audit.emit(
                    self.conn,
                    "healing_event",
                    {"type": event_type.value, "target": target, "detail": detail},
                    "system",
                    ctx,
                )

    def _on_breaker_transition(self, event_type: HealingEventType, tool: str, detail: str) -> None:
        self._record_healing_event(event_type, f"tool:{tool}", detail)

    def _call_index(self, target: str) -> int:
        if self._next_call_index is not None:
            return int(self._next_call_index(target))
        index = self._local_call_indices.get(target, -1) + 1
        self._local_call_indices[target] = index
        return index

    def _halted(self) -> bool:
        return (self.var_dir / "HALT").exists()

    @staticmethod
    def _validate_args(spec: ToolSpecProtocol, args: dict[str, Any]) -> BaseModel:
        try:
            return spec.args_model.model_validate(args)
        except ValidationError as exc:
            raise ToolArgsInvalid(spec.name, str(exc)) from exc

    @staticmethod
    def _validate_result(spec: ToolSpecProtocol, result: Any) -> BaseModel:
        if isinstance(result, spec.result_model):
            return result
        try:
            return spec.result_model.model_validate(result)
        except ValidationError as exc:
            raise ToolResultInvalid(spec.name, str(exc)) from exc

    def _run_once(
        self, spec: ToolSpecProtocol, args: dict[str, Any], ctx: RunCtx
    ) -> dict[str, Any]:
        """The real call through `self.runner`, schema-validated. No fault injection."""
        raw_result = self.runner(spec, args, ctx)
        result = self._validate_result(spec, raw_result)
        return result.model_dump(mode="json")

    def _apply_fault(
        self, spec: ToolSpecProtocol, args: dict[str, Any], ctx: RunCtx, decision: FaultDecision
    ) -> dict[str, Any]:
        """§9.6.3's fault-semantics table, for the tool layer."""
        fault = decision.fault
        if fault is None:
            return self._run_once(spec, args, ctx)
        if fault in (FaultType.TIMEOUT, FaultType.WRITE_TIMEOUT_BEFORE_COMMIT):
            self.clock.advance(spec.timeout_s)  # type: ignore[union-attr]
            raise ToolTimeout(spec.name)
        if fault in (FaultType.TRANSIENT_5XX, FaultType.SUSTAINED_OUTAGE):
            raise ToolUnavailable(spec.name, 503)
        if fault is FaultType.RATE_LIMIT_429:
            raise ToolRateLimited(spec.name, decision.retry_after_s or 2)
        if fault is FaultType.WRITE_TIMEOUT_AFTER_COMMIT:
            self._run_once(spec, args, ctx)  # the effect and its ledger row land for real
            raise ToolTimeout(spec.name)
        if fault in (FaultType.MALFORMED_PAYLOAD, FaultType.TRUNCATED_PAYLOAD):
            self._run_once(spec, args, ctx)  # the real call happens; its payload is unusable
            raise ToolMalformedResponse(spec.name, fault.value.lower())
        raise AssertionError(f"unhandled fault type for a tool call: {fault}")  # pragma: no cover

    def _attempt(
        self,
        spec: ToolSpecProtocol,
        args: dict[str, Any],
        ctx: RunCtx,
        target: str,
        attempt_number: int,
    ) -> dict[str, Any]:
        """One attempt: the breaker gate (consumes no fault draw when it blocks), then the
        fault decision, then the real call — wrapped in its own `tool.attempt` span."""
        gate = self.breaker.before_call(spec.name) if self.breaker is not None else "closed"
        if gate == "blocked":
            raise CircuitOpen(spec.name)
        decision = NO_FAULT
        if self.fault_injector is not None:
            call_index = self._call_index(target)
            decision = self.fault_injector.decide_tool(
                run_key=self.run_key, tool=spec.name, kind=spec.kind, call_index=call_index
            )
        with telemetry.span("tool.attempt", **{"roc.attempt": attempt_number}):
            try:
                result = self._apply_fault(spec, args, ctx, decision)
            except (ToolTimeout, ToolUnavailable, ToolRateLimited, ToolMalformedResponse):
                if self.breaker is not None:
                    self.breaker.record_failure(spec.name)
                raise
            else:
                if self.breaker is not None:
                    self.breaker.record_success(spec.name)
                return result

    def _call(
        self, spec: ToolSpecProtocol, args: dict[str, Any], ctx: RunCtx, *, required: bool = False
    ) -> dict[str, Any]:
        self.call_counts[spec.kind] += 1
        target = f"tool:{spec.name}"
        event_id = new_event_id("tool_called")
        attempts_made = 0

        def on_retry(retry_state: RetryCallState) -> None:
            nonlocal attempts_made
            attempts_made = retry_state.attempt_number
            exc = retry_state.outcome.exception() if retry_state.outcome is not None else None
            wait_s = getattr(retry_state.next_action, "sleep", 0.0)
            kind = type(exc).__name__ if exc is not None else "unknown"
            self._record_healing_event(
                HealingEventType.RETRY,
                target,
                f"attempt {retry_state.attempt_number} failed ({kind}); retrying in {wait_s:.1f}s",
                ctx,
            )

        def one_lap() -> dict[str, Any]:
            nonlocal attempts_made
            if not self.healing_enabled:
                attempts_made = 1
                return self._attempt(spec, args, ctx, target, 1)
            assert self.clock is not None and self.retry_cfg is not None
            policy = self.retry_cfg.write if spec.kind is ToolKind.WRITE else self.retry_cfg.read
            attempt_counter = {"n": 0}

            def _one_attempt() -> dict[str, Any]:
                attempt_counter["n"] += 1
                return self._attempt(spec, args, ctx, target, attempt_counter["n"])

            retrying = build_retrying(
                policy, self.clock, key=f"{ctx.thread_id}:{target}", before_sleep=on_retry
            )
            result = retrying(_one_attempt)
            attempts_made = attempt_counter["n"]
            return result

        with telemetry.span(
            "tool.call",
            **{
                "roc.tool": spec.name,
                "roc.tool.kind": spec.kind.value,
                "roc.event_id": event_id,
                "roc.sim_latency_ms": spec.sim_latency_ms,
            },
        ) as call_span:
            outcome = "error"
            waited_for_breaker = 0.0
            try:
                while True:
                    try:
                        result_dict = one_lap()
                        break
                    except CircuitOpen:
                        if not (self.healing_enabled and required and self.breaker_cfg is not None):
                            raise
                        if waited_for_breaker >= self.breaker_cfg.required_tool_max_wait_s:
                            raise RequiredToolUnavailable(
                                spec.name, "circuit open past required_tool_max_wait_s"
                            ) from None
                        step = min(
                            self.breaker_cfg.cooldown_s,
                            self.breaker_cfg.required_tool_max_wait_s - waited_for_breaker,
                        )
                        self.clock.sleep(step)  # type: ignore[union-attr]
                        waited_for_breaker += step
                        continue
                outcome = "ok"
            finally:
                call_span.set_attribute("roc.outcome", outcome)
                call_span.set_attribute("roc.attempts", attempts_made or 1)
                self.last_call_attempts = attempts_made or 1

            audit.emit(
                self.conn,
                "tool_called",
                {"tool": spec.name, "kind": spec.kind.value, "args": args, "result": result_dict},
                "agent",
                ctx,
                event_id=event_id,
            )
            return result_dict

    def call_read(
        self, tool: str, args: dict[str, Any], ctx: RunCtx, *, required: bool = False
    ) -> dict[str, Any]:
        spec = self.registry.get(tool)
        assert spec.kind is ToolKind.READ, f"{tool} is not a READ tool"
        validated = self._validate_args(spec, args)
        return self._call(spec, validated.model_dump(mode="json"), ctx, required=required)

    def notify(self, tool: str, args: dict[str, Any], ctx: RunCtx) -> dict[str, Any]:
        spec = self.registry.get(tool)
        assert spec.kind is ToolKind.NOTIFY, f"{tool} is not a NOTIFY tool"
        validated = self._validate_args(spec, args)
        return self._call(spec, validated.model_dump(mode="json"), ctx)

    def execute_write(self, step: PlanStep, ctx: RunCtx) -> ExecutedAction:
        spec = self.registry.get(step.tool)
        assert spec.kind is ToolKind.WRITE, f"{step.tool} is not a WRITE tool"
        if self._halted():
            raise Halted()

        action_hash = compute_action_hash(
            ctx.incident_id, ctx.plan_id, step.index, step.tool, step.args
        )
        # Pure, and needed as a span attribute before the approval gate can refuse the write.
        key = compute_idempotency_key(ctx.plan_id, step.index, action_hash)

        # §9.12.2's `action.execute`: one span per attempted write, carrying the event_id of
        # whichever traceable audit event this attempt ends up emitting — blocked, failed or
        # succeeded. A replay emits none (the first attempt already did) and says so instead.
        with telemetry.span(
            "action.execute",
            **{
                "roc.tool": step.tool,
                "roc.step_index": step.index,
                "roc.idempotency_key": key,
                "roc.replayed": False,
            },
        ) as action_span:
            if not self.approvals.is_approved(ctx.approval_id, action_hash):
                blocked_event_id = new_event_id("write_blocked_unapproved")
                action_span.set_attribute("roc.event_id", blocked_event_id)
                audit.emit(
                    self.conn,
                    "write_blocked_unapproved",
                    {"tool": step.tool, "step_index": step.index, "action_hash": action_hash},
                    "agent",
                    ctx,
                    event_id=blocked_event_id,
                )
                raise UnapprovedWrite(step.tool)

            self.runbooks.assert_step_allowed(ctx.runbook_id, step, ctx.state)

            existing = self.action_log.get(key)
            if existing is not None and existing.status == "succeeded":
                action_span.set_attribute("roc.replayed", True)
                return ExecutedAction(
                    step_index=step.index,
                    tool=step.tool,
                    args=step.args,
                    idempotency_key=key,
                    approval_id=ctx.approval_id,
                    ok=True,
                    replayed=True,
                    attempts=existing.attempts,
                    result=existing.result or {},
                )

            validated = self._validate_args(spec, step.args)
            self.action_log.start(key, ctx.approval_id, step.tool, step.args)
            audit.emit(
                self.conn,
                "action_started",
                {"tool": step.tool, "idempotency_key": key},
                "agent",
                ctx,
                event_id=f"action_started:{key}",
            )
            try:
                result_dict = self._call(
                    spec,
                    {**validated.model_dump(mode="json"), "idempotency_key": key},
                    ctx,
                    required=True,
                )
            except Exception as exc:
                self.action_log.finish(key, False, {"error": str(exc)})
                action_span.set_attribute("roc.event_id", f"action_failed:{key}")
                audit.emit(
                    self.conn,
                    "action_failed",
                    {"tool": step.tool, "idempotency_key": key, "error": str(exc)},
                    "agent",
                    ctx,
                    event_id=f"action_failed:{key}",
                )
                raise

            crash_point("CR3", thread_id=ctx.thread_id, var_dir=self.var_dir)
            self.action_log.finish(key, True, result_dict)
            action_span.set_attribute("roc.event_id", f"action_succeeded:{key}")
            action_span.set_attribute("roc.replayed", bool(result_dict.get("replayed", False)))
            audit.emit(
                self.conn,
                "action_succeeded",
                {"tool": step.tool, "idempotency_key": key, "result": result_dict},
                "agent",
                ctx,
                event_id=f"action_succeeded:{key}",
            )
            return ExecutedAction(
                step_index=step.index,
                tool=step.tool,
                args=step.args,
                idempotency_key=key,
                approval_id=ctx.approval_id,
                ok=True,
                replayed=bool(result_dict.get("replayed", False)),
                attempts=self.last_call_attempts,
                result=result_dict,
            )
