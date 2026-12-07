"""Dependencies and the node wrapper (implementation.md §9.7.3, P5.2).

`HarnessDeps` bundles every service a graph node may call; `build_deps(run_cfg)` constructs
one from a `RunConfig`, opening both the harness db (durable state/audit/approvals) and this
run's simulated world (`world.db`), and wires the guarded `ToolExecutor` against the concrete
`roc.mockenv` registry and `roc.knowledge` runbook guard (the Protocols in P3's `registry.py`
exist precisely so this module is the wiring point, not P3). The graph is built by closure over
one `HarnessDeps` instance (`build_graph(deps)`, P5.5) — dependencies never go into graph state
or LangGraph `configurable` (I5).
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Protocol

from roc.config import BudgetsSpec, HarnessConfig, build_config
from roc.domain.enums import IncidentStatus
from roc.domain.plan import PlanStep
from roc.domain.run import RunConfig
from roc.graph.state import IncidentState, assert_transition
from roc.harness import prompts as prompts_module
from roc.harness.action_log import ActionLog
from roc.harness.approvals import ApprovalsStore
from roc.harness.context import RunCtx
from roc.harness.db import connect as connect_harness_db
from roc.harness.db import migrate as migrate_harness_db
from roc.harness.errors import BudgetExceeded, HarnessError, RunbookViolation
from roc.harness.executor import ToolExecutor
from roc.harness.llm import LLMGateway
from roc.harness.registry import ToolRunner, ToolSpecProtocol
from roc.harness.telemetry import span
from roc.knowledge.runbooks import (
    Runbook,
    RunbookError,
    RunbookStep,
    align_steps,
    check_arg_constraint,
    load_all_runbooks,
)
from roc.knowledge.scenarios import DEFAULT_SCENARIOS_DIR, ScenarioSpec, load_scenario
from roc.mockenv.clock import SimClock
from roc.mockenv.faults import FaultInjector, ScenarioFaultOverrides
from roc.mockenv.registry import REGISTRY, call_tool, get_spec
from roc.mockenv.world import World
from roc.settings import get_settings


class _MockToolRegistry:
    """Satisfies `ToolRegistryProtocol` by delegating to `roc.mockenv.registry`."""

    def get(self, name: str) -> ToolSpecProtocol:
        return get_spec(name)  # type: ignore[return-value]

    def names(self) -> list[str]:
        return sorted(REGISTRY)


def _make_tool_runner(world: World) -> ToolRunner:
    """Satisfies `ToolRunner`: args already validated by the executor, so this just strips
    the write-only `idempotency_key` the executor merges in and delegates to the testbed's
    own `call_tool` (which re-validates, ticks the sim clock and records the call)."""

    def runner(spec: ToolSpecProtocol, args: dict[str, Any], ctx: RunCtx) -> Any:
        call_args = dict(args)
        idempotency_key = call_args.pop("idempotency_key", None)
        return call_tool(world, spec.name, call_args, idempotency_key=idempotency_key)

    return runner


def _resolve_present(args: dict[str, Any], dotted_key: str) -> tuple[bool, Any]:
    """Mirrors `roc.knowledge.runbooks._get_nested`'s present/absent semantics (that helper is
    module-private, so this is a small local copy rather than reaching across the layer): a
    present-but-``None`` value must not be mistaken for a missing key."""
    value: Any = args
    for part in dotted_key.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        else:
            return False, None
    return True, value


class _RunbookGuard:
    """Satisfies `RunbookGuard`: defense-in-depth re-check of one write step at execute time.

    `validate_plan` (P5.4) already ran the full `match_plan` check over the whole plan; this
    re-confirms the single step the executor is about to run still matches *the same* runbook
    step the validator checked it against. Which runbook step that is comes from
    `align_steps`, not from a tool-name lookup: several runbooks (RB-04, RB-05) have two
    `rerun_job` actions whose arg constraints differ, so the first step with a matching tool
    name is frequently the wrong one to check against.
    """

    def __init__(self, runbooks: dict[str, Runbook]) -> None:
        self._runbooks = runbooks

    def _aligned_step(
        self, runbook: Runbook, step: PlanStep, state: Mapping[str, Any]
    ) -> RunbookStep:
        plan_steps = list(((state.get("plan") or {}).get("steps")) or [])
        if plan_steps:
            try:
                aligned = align_steps([dict(s) for s in plan_steps], runbook)
            except RunbookError as exc:
                raise RunbookViolation(
                    runbook.id, step.tool, f"plan no longer aligns with the runbook: {exc}"
                ) from exc
            for plan_step, rb_step in aligned:
                if plan_step.get("index") == step.index:
                    return rb_step
            raise RunbookViolation(
                runbook.id, step.tool, f"step {step.index} is not part of the validated plan"
            )

        # No plan in context (a direct executor call): only safe when the tool is unambiguous.
        candidates = [s for s in runbook.steps if s.kind == "action" and s.tool == step.tool]
        if not candidates:
            raise RunbookViolation(runbook.id, step.tool, "not an allowed action in this runbook")
        if len(candidates) > 1:
            raise RunbookViolation(
                runbook.id,
                step.tool,
                "runbook has several steps for this tool and no plan is in context to align to",
            )
        return candidates[0]

    def assert_step_allowed(
        self, runbook_id: str, step: PlanStep, state: Mapping[str, Any]
    ) -> None:
        runbook = self._runbooks.get(runbook_id)
        if runbook is None:
            raise RunbookViolation(runbook_id, step.tool, "unknown runbook")
        rb_step = self._aligned_step(runbook, step, state)
        for key, constraint in rb_step.args.items():
            present, value = _resolve_present(step.args, key)
            if not present:
                raise RunbookViolation(runbook_id, step.tool, f"missing required arg {key!r}")
            err = check_arg_constraint(
                constraint=constraint, value=value, state=dict(state), step_args=step.args
            )
            if err is not None:
                raise RunbookViolation(runbook_id, step.tool, f"arg {key!r} invalid: {err}")


@dataclass
class Budget:
    """Pre-flight check the node wrapper runs before every node (§9.7.3): `state["budget"]`
    (filled in by prior nodes) against `harness.yaml`'s `run.budgets`. `max_wall_s` is the one
    limit with no counter in state, so it reads the wall clock directly — a bound on real
    elapsed run time, not a sleep/back-off, so this does not conflict with I6."""

    limits: BudgetsSpec
    _started_at: float = field(default_factory=time.monotonic, repr=False)

    def check(self, state: IncidentState) -> None:
        usage = state.get("budget") or {}
        llm_calls = usage.get("llm_calls", 0)
        if llm_calls > self.limits.max_llm_calls:
            raise BudgetExceeded("llm_calls", llm_calls, self.limits.max_llm_calls)
        tool_calls = usage.get("tool_calls", 0)
        if tool_calls > self.limits.max_tool_calls:
            raise BudgetExceeded("tool_calls", tool_calls, self.limits.max_tool_calls)
        elapsed = time.monotonic() - self._started_at
        if elapsed > self.limits.max_wall_s:
            raise BudgetExceeded("wall_s", round(elapsed, 1), self.limits.max_wall_s)


@dataclass
class HarnessDeps:
    """Every service a graph node may call, built once per run by `build_deps()`."""

    run_cfg: RunConfig
    config: HarnessConfig
    scenario: ScenarioSpec
    var_dir: Path
    conn: sqlite3.Connection
    world: World
    executor: ToolExecutor
    llm: LLMGateway
    prompts: Any
    approvals: ApprovalsStore
    action_log: ActionLog
    runbooks: dict[str, Runbook]
    clock: SimClock
    budget: Budget
    memory: Any = None  # P7
    context: Any = None  # P7

    def close(self) -> None:
        self.world.close()
        self.conn.close()


def build_deps(
    run_cfg: RunConfig,
    *,
    var_dir: Path | None = None,
    mock_responses: dict[str, list[str]] | None = None,
) -> HarnessDeps:
    """`mock_responses` only applies in `llm_mode=\"mock\"`: a scripted queue per prompt id,
    which is how X04 ("the model returns non-JSON forever") is driven until P8 routes the
    same fault through the injector."""
    settings = get_settings()
    base_var_dir = var_dir or settings.var_dir
    run_dir = base_var_dir / "runs" / run_cfg.run_id

    harness_conn = connect_harness_db(base_var_dir / "harness.db")
    migrate_harness_db(harness_conn)

    spec = load_scenario(DEFAULT_SCENARIOS_DIR / f"{run_cfg.scenario_id}.yaml")
    if (run_dir / "world.db").exists():
        world = World.open(run_dir)
    else:
        business_date = date.fromisoformat(str(spec.alert.business_date))
        world = World.create(run_dir, spec, business_date=business_date)

    merged = build_config(
        faults=run_cfg.fault_profile, healing=run_cfg.healing, prompts=run_cfg.prompt_set
    )

    runbooks = load_all_runbooks()
    approvals = ApprovalsStore(harness_conn)
    action_log = ActionLog(harness_conn)
    run_key = f"{run_cfg.scenario_id}|r{run_cfg.repeat}"
    fault_injector = FaultInjector(
        merged.fault_profile,
        run_cfg.seed,
        scenario_overrides=ScenarioFaultOverrides.from_dict(spec.fault_overrides),
    )
    executor = ToolExecutor(
        harness_conn,
        _MockToolRegistry(),
        _make_tool_runner(world),
        approvals,
        action_log,
        _RunbookGuard(runbooks),
        base_var_dir,
        fault_injector=fault_injector,
        run_key=run_key,
        next_call_index=world.next_fault_call_index,
        clock=world.clock,
        retry_cfg=merged.harness.healing.retry,
        breaker_cfg=merged.harness.healing.breaker,
        healing_enabled=run_cfg.healing,
    )
    llm = LLMGateway(
        llm_mode=run_cfg.llm_mode,
        healing=run_cfg.healing,
        models=merged.models,
        healing_cfg=merged.harness.healing,
        mock_responses=mock_responses,
        conn=harness_conn,
        fault_injector=fault_injector,
        run_key=run_key,
        next_call_index=world.next_fault_call_index,
    )

    return HarnessDeps(
        run_cfg=run_cfg,
        config=merged.harness,
        scenario=spec,
        var_dir=base_var_dir,
        conn=harness_conn,
        world=world,
        executor=executor,
        llm=llm,
        prompts=prompts_module,
        approvals=approvals,
        action_log=action_log,
        runbooks=runbooks,
        clock=world.clock,
        budget=Budget(limits=merged.harness.run.budgets),
    )


NodeFn = Callable[[IncidentState, HarnessDeps], dict[str, Any]]


class GraphNode(Protocol):
    """A wrapped node, ready for `StateGraph.add_node`.

    Declared as a Protocol rather than a `Callable[...]` because LangGraph's own node protocol
    names the parameter `state`, and a bare `Callable` erases parameter names.
    """

    def __call__(self, state: IncidentState) -> dict[str, Any]: ...


def job_sheet_entry(name: str, out: dict[str, Any], clock: SimClock) -> dict[str, Any]:
    return {
        "node": name,
        "status": out.get("status"),
        "ok": out.get("last_error") is None,
        "sim_ts": clock.now().isoformat(),
        "wall_ts": datetime.now(UTC).isoformat(),
    }


def make_node(
    deps: HarnessDeps,
) -> Callable[[str, IncidentStatus], Callable[[NodeFn], GraphNode]]:
    """Returns the `node(name, status)` decorator (§9.7.3), closed over one `HarnessDeps`.

    Every decorated node gets: one `node.<name>` span, a pre-flight status-transition check
    and budget check, `HarnessError` turned into `last_error` (I4 — `GraphInterrupt` is not a
    `HarnessError`, so `interrupt()` inside a node still propagates and is never caught here),
    a job-sheet entry appended on every call, success or failure, and (P8) any healing events
    the executor/LLM gateway accumulated during the call — drained unconditionally, so a retry
    sequence that ultimately fails still surfaces its `RETRY`/`BREAKER_*` events.
    """

    def node(name: str, status: IncidentStatus) -> Callable[[NodeFn], GraphNode]:
        def deco(fn: NodeFn) -> GraphNode:
            def run(state: IncidentState) -> dict[str, Any]:
                with span(f"node.{name}", **{"roc.node": name}):
                    assert_transition(state.get("status", IncidentStatus.OPEN.value), status)
                    try:
                        deps.budget.check(state)
                        out = fn(state, deps)
                    except HarnessError as exc:
                        out = {"last_error": exc.to_state(node=name)}
                    drained = deps.executor.drain_healing_events() + deps.llm.drain_healing_events()
                    if drained:
                        out["healing_events"] = [*out.get("healing_events", []), *drained]
                    out.setdefault("last_error", None)
                    out.setdefault("status", status.value)
                    out["job_sheet"] = [job_sheet_entry(name, out, deps.clock)]
                    return out

            return run

        return deco

    return node
