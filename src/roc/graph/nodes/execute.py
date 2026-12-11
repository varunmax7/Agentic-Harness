"""`execute` and `verify` (implementation.md §9.7.3 node contract table).

`execute` — Reads: plan, approval. Writes: executed_actions. Check steps poll their own read
tool until the step's `until` (`{field, equals}`) holds, waiting on the **sim** clock between
polls (I6: `SimClock.sleep` is the only sleep in `src/roc`); action steps go through
`ToolExecutor.execute_write`, which is where approval binding (I2), the idempotency key (I3)
and the HALT check (I13) are enforced. A check that never comes true raises
`PreconditionTimeout`; a refused or failed write raises out of the executor. Routing turns any
of those into `escalate`.

`verify` — Reads: the runbook's verification templates, alert, diagnosis. Writes: verification.
Each condition is observed through a read tool (`roc/graph/observe.py`), never against world
internals. A read that fails marks that one check failed rather than killing the node, so a
partially-observable world still produces a verdict. The verdict is wrapped in a `verify.check`
span carrying its `verification_completed` event_id (§9.12.2).
"""

from typing import Any

from roc.domain.execution import Verification, VerificationCheck
from roc.domain.ids import new_event_id
from roc.domain.plan import PlanStep, RemediationPlan
from roc.graph.deps import HarnessDeps
from roc.graph.observe import expand_verification, observe
from roc.graph.state import IncidentState
from roc.harness import audit, telemetry
from roc.harness.context import RunCtx
from roc.harness.errors import HarnessError, NoRunbookMatch, PreconditionTimeout
from roc.runtime.crash import crash_point


def _ctx(deps: HarnessDeps, state: IncidentState, plan: RemediationPlan) -> RunCtx:
    approval = state.get("approval") or {}
    request = approval.get("request") or {}
    return RunCtx(
        run_id=deps.run_cfg.run_id,
        thread_id=deps.run_cfg.thread_id,
        incident_id=deps.run_cfg.incident_id,
        plan_id=plan.plan_id,
        approval_id=str(request.get("approval_id", "")),
        runbook_id=plan.runbook_id,
        state=dict(state),
    )


def _until_holds(until: dict[str, Any] | None, result: dict[str, Any]) -> bool:
    if not until:
        return True
    return bool(result.get(str(until.get("field"))) == until.get("equals"))


def _poll_check(deps: HarnessDeps, ctx: RunCtx, step: PlanStep) -> dict[str, Any]:
    """Poll a check step's own read tool until its `until` holds, on the sim clock."""
    wait = step.wait or deps.config.checks.default_wait.model_dump(mode="json")
    max_polls = max(1, int(wait.get("max_polls", 1)))
    interval_s = float(wait.get("interval_s", 0))

    result: dict[str, Any] = {}
    for poll in range(max_polls):
        result = deps.executor.call_read(step.tool, step.args, ctx)
        if _until_holds(step.until, result):
            return result
        if poll < max_polls - 1:
            deps.clock.sleep(interval_s)
    raise PreconditionTimeout(step.tool, max_polls, f"{step.until} never held; last={result}")


def execute(state: IncidentState, deps: HarnessDeps) -> dict[str, Any]:
    plan = RemediationPlan.model_validate(state["plan"])
    ctx = _ctx(deps, state, plan)
    crash_point("CR2", thread_id=deps.run_cfg.thread_id, var_dir=deps.var_dir)

    executed: list[dict[str, Any]] = []
    failure: HarnessError | None = None
    for step in plan.steps:
        try:
            if step.kind == "check":
                _poll_check(deps, ctx, step)
                continue
            action = deps.executor.execute_write(step, ctx)
        except HarnessError as exc:
            # Whatever already landed has to survive into state: the world has changed, the
            # action log and the audit chain know about it, and the escalation packet and the
            # report are built from `executed_actions`. Letting the error unwind the whole
            # node would hand a human an escalation that claims nothing was touched.
            failure = exc
            break
        executed.append(action.model_dump(mode="json"))
        crash_point("CR4", thread_id=deps.run_cfg.thread_id, var_dir=deps.var_dir)

    budget = dict(state.get("budget") or {})
    budget["tool_calls"] = sum(deps.executor.call_counts.values())
    out: dict[str, Any] = {"executed_actions": executed, "budget": budget}
    if failure is not None:
        out["last_error"] = failure.to_state(node="execute")
    return out


def verify(state: IncidentState, deps: HarnessDeps) -> dict[str, Any]:
    plan = RemediationPlan.model_validate(state["plan"])
    runbook = deps.runbooks.get(plan.runbook_id)
    if runbook is None:
        raise NoRunbookMatch(f"cannot verify against unknown runbook {plan.runbook_id!r}")

    ctx = _ctx(deps, state, plan)
    conditions = expand_verification(
        [t.model_dump(mode="json") for t in runbook.verification],
        alert=dict(state.get("alert", {})),
        plan=plan.model_dump(mode="json"),
        diagnosis=dict(state.get("diagnosis") or {}),
        executed_actions=list(state.get("executed_actions", [])),
    )

    # §9.12.2's `verify.check`: one span over the whole verdict — the per-condition reads are
    # its child `tool.call` spans — carrying the event_id of the `verification_completed`
    # event it ends with (§9.12.4).
    with telemetry.span("verify.check", **{"roc.runbook_id": plan.runbook_id}) as verify_span:
        checks: list[VerificationCheck] = []
        for condition in conditions:
            try:
                passed, tool, args, observed = observe(deps.executor, ctx, condition)
            except HarnessError as exc:
                checks.append(
                    VerificationCheck(
                        name=str(condition.get("type")),
                        tool="",
                        args={},
                        expected=condition,
                        observed={"error": str(exc)},
                        passed=False,
                    )
                )
                continue
            checks.append(
                VerificationCheck(
                    name=str(condition.get("type")),
                    tool=tool,
                    args=args,
                    expected=condition,
                    observed=observed,
                    passed=passed,
                )
            )

        verification = Verification(
            passed=bool(checks) and all(c.passed for c in checks), checks=checks
        )
        event_id = new_event_id("verification_completed", f"{plan.plan_id}-{len(checks)}")
        verify_span.set_attribute("roc.event_id", event_id)
        verify_span.set_attribute("roc.checks", len(checks))
        verify_span.set_attribute("roc.passed", verification.passed)
        audit.emit(
            deps.conn,
            "verification_completed",
            {"passed": verification.passed, "checks": [c.model_dump(mode="json") for c in checks]},
            "agent",
            ctx,
            event_id=event_id,
        )

    budget = dict(state.get("budget") or {})
    budget["tool_calls"] = sum(deps.executor.call_counts.values())
    failed = [c.name for c in checks if not c.passed]
    return {
        "verification": verification.model_dump(mode="json"),
        "feedback": [f"verification failed: {', '.join(failed)}"] if failed else [],
        "budget": budget,
    }
