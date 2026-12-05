"""The guarded ToolExecutor (implementation.md §9.8.4) — invariants I1, I2, I3, I13.

I1: this is the only module through which tools are called anywhere in roc. Every call —
read, write, or notify — gets one `tool.call` span (wrapping one `tool.attempt` span, since
healing/fault injection are no-ops until P8) and one `tool_called` audit event. Writes are
additionally gated by approval binding and tracked in the action log for idempotent replay.
"""

import sqlite3
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from roc.domain.enums import ToolKind
from roc.domain.execution import ExecutedAction
from roc.domain.ids import compute_action_hash, compute_idempotency_key, new_event_id
from roc.domain.plan import PlanStep
from roc.harness import audit, telemetry
from roc.harness.action_log import ActionLog
from roc.harness.approvals import ApprovalsStore
from roc.harness.context import RunCtx
from roc.harness.errors import Halted, ToolArgsInvalid, ToolResultInvalid, UnapprovedWrite
from roc.harness.registry import RunbookGuard, ToolRegistryProtocol, ToolRunner, ToolSpecProtocol
from roc.runtime.crash import crash_point


class ToolExecutor:
    def __init__(
        self,
        conn: sqlite3.Connection,
        registry: ToolRegistryProtocol,
        runner: ToolRunner,
        approvals: ApprovalsStore,
        action_log: ActionLog,
        runbooks: RunbookGuard,
        var_dir: Path,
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

    def _call_traced(
        self, spec: ToolSpecProtocol, args: dict[str, Any], ctx: RunCtx
    ) -> dict[str, Any]:
        """One tool.call span (one tool.attempt span inside) + one tool_called audit event.

        Also increments the per-kind budget counter and sets the §9.12.2 tool.call
        attributes (roc.event_id, roc.outcome, roc.attempts, roc.sim_latency_ms) that the
        node wrapper (P5.2) and healing (P8) will read.
        """
        self.call_counts[spec.kind] += 1
        event_id = new_event_id("tool_called")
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
            try:
                with telemetry.span("tool.attempt", **{"roc.attempt": 1}):
                    raw_result = self.runner(spec, args, ctx)
                result = self._validate_result(spec, raw_result)
                result_dict = result.model_dump(mode="json")
                outcome = "ok"
            finally:
                call_span.set_attribute("roc.outcome", outcome)
                call_span.set_attribute("roc.attempts", 1)

            audit.emit(
                self.conn,
                "tool_called",
                {
                    "tool": spec.name,
                    "kind": spec.kind.value,
                    "args": args,
                    "result": result_dict,
                },
                "agent",
                ctx,
                event_id=event_id,
            )
            return result_dict

    def call_read(self, tool: str, args: dict[str, Any], ctx: RunCtx) -> dict[str, Any]:
        spec = self.registry.get(tool)
        assert spec.kind is ToolKind.READ, f"{tool} is not a READ tool"
        validated = self._validate_args(spec, args)
        return self._call_traced(spec, validated.model_dump(mode="json"), ctx)

    def notify(self, tool: str, args: dict[str, Any], ctx: RunCtx) -> dict[str, Any]:
        spec = self.registry.get(tool)
        assert spec.kind is ToolKind.NOTIFY, f"{tool} is not a NOTIFY tool"
        validated = self._validate_args(spec, args)
        return self._call_traced(spec, validated.model_dump(mode="json"), ctx)

    def execute_write(self, step: PlanStep, ctx: RunCtx) -> ExecutedAction:
        spec = self.registry.get(step.tool)
        assert spec.kind is ToolKind.WRITE, f"{step.tool} is not a WRITE tool"
        if self._halted():
            raise Halted()

        action_hash = compute_action_hash(
            ctx.incident_id, ctx.plan_id, step.index, step.tool, step.args
        )
        if not self.approvals.is_approved(ctx.approval_id, action_hash):
            audit.emit(
                self.conn,
                "write_blocked_unapproved",
                {"tool": step.tool, "step_index": step.index, "action_hash": action_hash},
                "agent",
                ctx,
            )
            raise UnapprovedWrite(step.tool)

        self.runbooks.assert_step_allowed(ctx.runbook_id, step, ctx.state)
        key = compute_idempotency_key(ctx.plan_id, step.index, action_hash)

        existing = self.action_log.get(key)
        if existing is not None and existing.status == "succeeded":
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
            result_dict = self._call_traced(
                spec, {**validated.model_dump(mode="json"), "idempotency_key": key}, ctx
            )
        except Exception as exc:
            self.action_log.finish(key, False, {"error": str(exc)})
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
            replayed=False,
            attempts=1,
            result=result_dict,
        )
