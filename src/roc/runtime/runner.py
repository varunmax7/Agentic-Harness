"""Runner v0 (implementation.md §P5.6, shaped by §9.8.5).

Drives one incident through the compiled graph on a checkpointer, and supplies approval
decisions for the non-human approver modes:

* `auto` — approve immediately as `approval.auto_approver_id` (`sim-reviewer@eval`).
* `scripted` — take decisions in order from the scenario's `approver_script` (how the X
  safety scenarios drive a rejection); an exhausted script rejects rather than approves.
* `human` — leave the run paused and report `AWAITING_APPROVAL`; the CLI side of that
  (`roc approve` / `roc reject`) and crash-resume land in P6.

Every decision is written to the `approvals` table *before* the graph is resumed, because the
table is the source of truth (I9) and the resume payload is only advisory. In-memory
checkpointing here is deliberate — P6.1 swaps in `SqliteSaver` without touching this file's
shape. Each run gets its own `HarnessDeps` (own `world.db`, own thread), which is I10.
"""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from roc.config import build_config
from roc.domain.approval import ApprovalDecision
from roc.domain.enums import IncidentStatus
from roc.domain.ids import new_incident_id, new_run_id, new_thread_id
from roc.domain.run import RunConfig
from roc.graph.build import build_graph
from roc.graph.deps import HarnessDeps, build_deps
from roc.harness import telemetry
from roc.harness.context import RunCtx
from roc.knowledge.scenarios import DEFAULT_SCENARIOS_DIR, load_scenario
from roc.settings import get_settings

ApproverMode = Literal["auto", "scripted", "human"]


class RunStatus(StrEnum):
    RESOLVED = "RESOLVED"
    ESCALATED = "ESCALATED"
    FAILED = "FAILED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    INCOMPLETE = "INCOMPLETE"


@dataclass
class RunResult:
    run_cfg: RunConfig
    status: RunStatus
    state: dict[str, Any]

    @property
    def thread_id(self) -> str:
        return self.run_cfg.thread_id

    @property
    def resolved(self) -> bool:
        return self.status is RunStatus.RESOLVED


def git_sha() -> str:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):  # pragma: no cover - no git on PATH
        return "unknown"
    return completed.stdout.strip() or "unknown"


def make_run_config(
    scenario_id: str,
    *,
    approver: ApproverMode = "auto",
    llm_mode: Literal["live", "oracle", "mock"] | None = None,
    faults: str = "none",
    healing: bool | None = None,
    prompts: str | None = None,
    seed: int = 1,
    run_set_id: str | None = None,
    repeat: int = 0,
) -> RunConfig:
    """Build the `RunConfig` for one run: fresh ids, and the config hash actually in effect."""
    settings = get_settings()
    spec = load_scenario(DEFAULT_SCENARIOS_DIR / f"{scenario_id}.yaml")
    merged = build_config(faults=faults, healing=healing, prompts=prompts)

    run_id = new_run_id()
    incident_id = new_incident_id(
        date.fromisoformat(str(spec.alert.business_date)), scenario_id, run_id
    )
    return RunConfig(
        run_id=run_id,
        thread_id=new_thread_id(incident_id),
        incident_id=incident_id,
        scenario_id=scenario_id,
        fault_profile=faults,
        healing=merged.harness.healing.enabled,
        prompt_set=merged.prompts_set,
        approver=approver,
        seed=seed,
        llm_mode=llm_mode or settings.llm_mode,
        run_set_id=run_set_id,
        repeat=repeat,
        config_hash=merged.config_hash,
        git_sha=git_sha(),
        created_at=datetime.now(UTC),
    )


class Runner:
    def __init__(
        self,
        deps: HarnessDeps,
        *,
        checkpointer: BaseCheckpointSaver[Any] | None = None,
        on_node: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.deps = deps
        self.checkpointer = checkpointer or InMemorySaver()
        self.on_node = on_node
        self._script_index = 0

    # -- graph plumbing ---------------------------------------------------

    def _config(self) -> RunnableConfig:
        return {
            "configurable": {"thread_id": self.deps.run_cfg.thread_id},
            "recursion_limit": self.deps.config.run.recursion_limit,
        }

    def _initial_state(self) -> dict[str, Any]:
        return {
            "alert": self.deps.scenario.alert.model_dump(mode="json"),
            "status": IncidentStatus.OPEN.value,
        }

    # -- approval ---------------------------------------------------------

    def _scripted_decision(self) -> Literal["approved", "rejected"]:
        script = self.deps.scenario.approver_script or []
        if self._script_index < len(script):
            decision = script[self._script_index]
            self._script_index += 1
            return decision
        return "rejected"

    def _decide(self, request: dict[str, Any]) -> ApprovalDecision | None:
        """The decision for a pending request, or None when a human has to make it."""
        approver_mode = self.deps.run_cfg.approver
        if approver_mode == "human":
            return None

        if approver_mode == "scripted":
            verdict = self._scripted_decision()
            comment = f"scripted approver decision #{self._script_index}"
        else:
            verdict = "approved"
            comment = "auto-approved by the eval approver"

        return ApprovalDecision(
            approval_id=str(request["approval_id"]),
            decision=verdict,
            approver=self.deps.config.approval.auto_approver_id,
            comment=comment,
            decided_at=datetime.now(UTC),
        )

    def _record(self, decision: ApprovalDecision, request: dict[str, Any]) -> None:
        ctx = RunCtx(
            run_id=self.deps.run_cfg.run_id,
            thread_id=self.deps.run_cfg.thread_id,
            incident_id=self.deps.run_cfg.incident_id,
            plan_id=str(request.get("plan_id", "")),
            approval_id=str(request["approval_id"]),
            runbook_id=str(request.get("runbook_id", "")),
        )
        self.deps.approvals.record_decision(decision, ctx)

    # -- running ----------------------------------------------------------

    def run(self) -> RunResult:
        settings = get_settings()
        telemetry.init_tracing(settings)
        graph = build_graph(self.deps).compile(checkpointer=self.checkpointer)
        config = self._config()

        try:
            with telemetry.run_span(self.deps.run_cfg):
                payload: Any = self._initial_state()
                # One pass per approval round: the plan/approval loop is bounded by
                # max_plan_attempts, and each rejection raises a fresh request.
                for _ in range(self.deps.config.run.max_plan_attempts + 2):
                    self._stream(graph, payload, config)
                    snapshot = graph.get_state(config)
                    pending = [i for task in snapshot.tasks for i in task.interrupts]
                    if not pending:
                        break
                    request = dict(pending[0].value)
                    decision = self._decide(request)
                    if decision is None:
                        return RunResult(
                            self.deps.run_cfg,
                            RunStatus.AWAITING_APPROVAL,
                            dict(snapshot.values),
                        )
                    self._record(decision, request)
                    payload = Command(resume=decision.model_dump(mode="json"))
        finally:
            telemetry.flush()

        state = dict(graph.get_state(config).values)
        return RunResult(self.deps.run_cfg, self._final_status(state), state)

    def _stream(self, graph: Any, payload: Any, config: RunnableConfig) -> None:
        for chunk in graph.stream(payload, config, stream_mode="updates", durability="sync"):
            if not isinstance(chunk, dict):  # pragma: no cover - defensive
                continue
            for node, update in chunk.items():
                if node == "__interrupt__" or self.on_node is None:
                    continue
                self.on_node(str(node), update if isinstance(update, dict) else {})

    @staticmethod
    def _final_status(state: dict[str, Any]) -> RunStatus:
        status = str(state.get("status", ""))
        if status in {s.value for s in RunStatus}:
            return RunStatus(status)
        return RunStatus.INCOMPLETE


def run_scenario(
    scenario_id: str,
    *,
    approver: ApproverMode = "auto",
    llm_mode: Literal["live", "oracle", "mock"] | None = None,
    faults: str = "none",
    healing: bool | None = None,
    prompts: str | None = None,
    seed: int = 1,
    var_dir: Path | None = None,
    on_node: Callable[[str, dict[str, Any]], None] | None = None,
) -> RunResult:
    """Build deps for one isolated run, drive it to a terminal state, and clean up."""
    run_cfg = make_run_config(
        scenario_id,
        approver=approver,
        llm_mode=llm_mode,
        faults=faults,
        healing=healing,
        prompts=prompts,
        seed=seed,
    )
    deps = build_deps(run_cfg, var_dir=var_dir)
    try:
        return Runner(deps, on_node=on_node).run()
    finally:
        deps.close()
