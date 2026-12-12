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

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from roc.config import BudgetsSpec, HarnessConfig, ModelsConfig, build_config
from roc.domain.enums import IncidentStatus
from roc.domain.plan import PlanStep
from roc.domain.run import RunConfig
from roc.graph.state import IncidentState, assert_transition
from roc.harness import prompts as prompts_module
from roc.harness.action_log import ActionLog
from roc.harness.approvals import ApprovalsStore
from roc.harness.context import RunCtx
from roc.harness.context.prompt_context import ContextBuilder
from roc.harness.db import HarnessConn, open_harness_db
from roc.harness.errors import BudgetExceeded, HarnessError, RunbookViolation
from roc.harness.executor import ToolExecutor
from roc.harness.llm import LLMGateway
from roc.harness.memory.long_term import LongTermMemory
from roc.harness.memory.short_term import job_sheet_entry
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

DEFAULT_TOKENISER_MODEL = "gpt-4o-mini"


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
    conn: HarnessConn
    world: World
    executor: ToolExecutor
    llm: LLMGateway
    prompts: Any
    approvals: ApprovalsStore
    action_log: ActionLog
    runbooks: dict[str, Runbook]
    clock: SimClock
    budget: Budget
    context: ContextBuilder | None = None
    memory_factory: Callable[[], tuple[LongTermMemory | None, bool]] | None = None
    owns_memory: bool = field(default=False, init=False)
    _memory: LongTermMemory | None = field(default=None, init=False, repr=False)
    _memory_opened: bool = field(default=False, init=False, repr=False)

    @property
    def memory(self) -> LongTermMemory | None:
        """Long-term memory, opened on first use.

        Lazily, because opening a Chroma client is the most expensive thing in `build_deps()`
        and most runs of most nodes never touch it — a graph unit test that only exercises
        `plan` should not pay for (or require) a vector store. `None` means memory is
        unavailable; every caller already has to handle that (§9.9.1).
        """
        if not self._memory_opened:
            self._memory, self.owns_memory = (
                self.memory_factory() if self.memory_factory is not None else (None, False)
            )
            self._memory_opened = True
        return self._memory

    def close(self) -> None:
        # An eval run's collection is private to that run (§9.9.1, I10), so it dies with it;
        # a persistent one must survive, because that is the point of long-term memory.
        if self._memory_opened and self._memory is not None and self.owns_memory:
            self._memory.drop()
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

    # `open_harness_db` already applies the schema for whichever backend it opened — this
    # used to re-run `migrate()` here, which was redundant on SQLite and wrong on Postgres
    # (it would re-apply the SQLite DDL, AUTOINCREMENT and all).
    # An eval run keeps its store local whatever `ROC_DATABASE_URL` says (I10, ADR 0009):
    # `roc eval` reads each run's rows back from its own `var_dir`, and 80 matrix runs sharing
    # one Postgres would both break that isolation and leave the matrix reading an empty file.
    harness_conn = open_harness_db(
        base_var_dir, backend="sqlite" if run_cfg.run_set_id is not None else None
    )

    spec = load_scenario(DEFAULT_SCENARIOS_DIR / f"{run_cfg.scenario_id}.yaml")
    if (run_dir / "world.db").exists():
        world = World.open(run_dir)
    else:
        business_date = date.fromisoformat(str(spec.alert.business_date))
        world = World.create(run_dir, spec, business_date=business_date)

    merged = build_config(
        faults=run_cfg.fault_profile,
        healing=run_cfg.healing,
        disable_mechanism=run_cfg.disable_mechanism,
        prompts=run_cfg.prompt_set,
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
    tokeniser = _tokeniser_model(merged.models)
    context = ContextBuilder(
        budgets=merged.harness.context.per_prompt_budget_tokens,
        model=tokeniser,
        count_tokens=lambda text: llm.count_tokens(tokeniser, text),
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
        context=context,
        memory_factory=lambda: build_memory(run_cfg, merged.harness, base_var_dir, harness_conn),
    )


def _tokeniser_model(models: ModelsConfig) -> str:
    """Which model's tokeniser the context builder counts with.

    The primary role, when `models.yaml` resolved one — the budgets are about *that* model's
    context window. `${ROC_PRIMARY_MODEL}` is empty in oracle/mock mode and on a machine with
    no keys; `litellm.token_counter` falls back to its default encoding for an unknown model
    name, which is what makes offline counting stable rather than an error.
    """
    primary = models.roles.get("primary")
    return primary.model if primary and primary.model else DEFAULT_TOKENISER_MODEL


def build_memory(
    run_cfg: RunConfig,
    config: HarnessConfig,
    var_dir: Path,
    conn: HarnessConn,
) -> tuple[LongTermMemory | None, bool]:
    """`(memory, owns_memory)` for one run (§9.9.1).

    An eval run (one with a `run_set_id`) gets an `EphemeralClient` and its own
    `incidents_<run_id>` collection, seeded from the frozen seed file and dropped when the run
    ends — that is the "ephemeral memory" half of I10. Every other run shares the persistent
    `var/chroma` collection so live incidents accumulate and survive a crash.

    Returning `None` rather than raising is deliberate: memory is the one service whose absence
    the graph already handles (`recall_memory` degrades, `write_report` records the miss), so a
    machine with no ONNX model downloaded can still run the whole pipeline.
    """
    settings = get_settings()
    embeddings = settings.embeddings
    max_distance = config.memory.distance_for(embeddings)
    isolated = config.memory.eval_isolation and run_cfg.run_set_id is not None
    try:
        if isolated:
            memory = LongTermMemory.ephemeral(
                run_cfg.run_id,
                embeddings=embeddings,
                top_k=config.memory.top_k,
                max_distance=max_distance,
                conn=conn,
            )
            memory.seed()
            return memory, True
        memory = LongTermMemory.persistent(
            var_dir,
            embeddings=embeddings,
            collection=config.memory.collection,
            top_k=config.memory.top_k,
            max_distance=max_distance,
            conn=conn,
        )
        return memory, False
    except HarnessError:
        return None, False


NodeFn = Callable[[IncidentState, HarnessDeps], dict[str, Any]]


class GraphNode(Protocol):
    """A wrapped node, ready for `StateGraph.add_node`.

    Declared as a Protocol rather than a `Callable[...]` because LangGraph's own node protocol
    names the parameter `state`, and a bare `Callable` erases parameter names.
    """

    def __call__(self, state: IncidentState) -> dict[str, Any]: ...


def make_node(
    deps: HarnessDeps,
) -> Callable[[str, IncidentStatus], Callable[[NodeFn], GraphNode]]:
    """Returns the `node(name, status)` decorator (§9.7.3), closed over one `HarnessDeps`.

    Every decorated node gets: one `node.<name>` span (§9.12.2: `roc.node`, `roc.status` and
    the budget counters, set once the node's update is known), a pre-flight status-transition
    check and budget check, `HarnessError` turned into `last_error` (I4 — `GraphInterrupt` is
    not a `HarnessError`, so `interrupt()` inside a node still propagates and is never caught
    here, which is also why the span attributes below are only set on a node that *returns*),
    a job-sheet entry appended on every call, success or failure, and (P8) any healing events
    the executor/LLM gateway accumulated during the call — drained unconditionally, so a retry
    sequence that ultimately fails still surfaces its `RETRY`/`BREAKER_*` events.
    """

    def node(name: str, status: IncidentStatus) -> Callable[[NodeFn], GraphNode]:
        def deco(fn: NodeFn) -> GraphNode:
            def run(state: IncidentState) -> dict[str, Any]:
                with span(f"node.{name}", **{"roc.node": name}) as node_span:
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
                    budget = out.get("budget") or state.get("budget") or {}
                    node_span.set_attribute("roc.status", str(out["status"]))
                    node_span.set_attribute(
                        "roc.budget.tool_calls", int(budget.get("tool_calls", 0))
                    )
                    node_span.set_attribute("roc.budget.llm_calls", int(budget.get("llm_calls", 0)))
                    if out["last_error"] is not None:
                        node_span.set_attribute("roc.error.kind", str(out["last_error"]["kind"]))
                    return out

            return run

        return deco

    return node
