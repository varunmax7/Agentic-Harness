"""Runner (implementation.md §P5.6/§P6.1/§P6.3, shaped by §9.8.5).

Drives one incident through the compiled graph on durable SQLite checkpoints
(`var/checkpoints.db`), and supplies approval decisions for the non-human approver modes:

* `auto` — approve immediately as `approval.auto_approver_id` (`sim-reviewer@eval`).
* `scripted` — take decisions in order from the scenario's `approver_script` (how the X
  safety scenarios drive a rejection); an exhausted script rejects rather than approves.
* `human` — leave the run paused and report `AWAITING_APPROVAL`; `roc approve`/`roc reject`
  record a decision and resume the same thread from a *different* process.

Every decision is written to the `approvals` table *before* the graph is resumed, because the
table is the source of truth (I9) and the resume payload is only advisory. The `runs` table
stores each thread's `RunConfig`, so `resume_run(thread_id)` can rebuild an identical
`HarnessDeps` (healing, faults, prompt set, llm mode) without the caller supplying anything but
the thread id — which is what lets `roc resume`/`roc approve` work after a crash, from a CLI
invocation that never saw the original `RunConfig`. Each run gets its own `HarnessDeps` (own
`world.db`, own thread), which is I10.
"""

import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite import SqliteSaver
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

#: DSNs whose checkpoint tables this process has already migrated. `PostgresSaver.setup()`
#: "MUST be called the first time the checkpointer is used" (its own docstring) and runs
#: migrations; `_with_graph` opens a checkpointer several times per run, so calling it every
#: time would add a round trip per interaction for no benefit.
_CHECKPOINT_TABLES_READY: set[str] = set()


def _ensure_checkpoint_tables(saver: Any, dsn: str) -> None:
    if dsn in _CHECKPOINT_TABLES_READY:
        return
    saver.setup()
    _CHECKPOINT_TABLES_READY.add(dsn)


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


class NoSuchRun(Exception):
    """`resume`/`decide` was asked about a thread_id the `runs` table has never seen."""

    def __init__(self, thread_id: str) -> None:
        super().__init__(f"no run recorded for thread {thread_id!r}")
        self.thread_id = thread_id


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
    disable_mechanism: Literal["retry", "breaker", "repair", "fallback"] | None = None,
    prompts: str | None = None,
    seed: int = 1,
    run_set_id: str | None = None,
    cell: str | None = None,
    repeat: int = 0,
) -> RunConfig:
    """Build the `RunConfig` for one run: fresh ids, and the config hash actually in effect."""
    settings = get_settings()
    spec = load_scenario(DEFAULT_SCENARIOS_DIR / f"{scenario_id}.yaml")
    merged = build_config(
        faults=faults, healing=healing, disable_mechanism=disable_mechanism, prompts=prompts
    )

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
        disable_mechanism=disable_mechanism,
        prompt_set=merged.prompts_set,
        approver=approver,
        seed=seed,
        llm_mode=llm_mode or settings.llm_mode,
        run_set_id=run_set_id,
        cell=cell,
        repeat=repeat,
        config_hash=merged.config_hash,
        git_sha=git_sha(),
        created_at=datetime.now(UTC),
    )


def load_run_config(thread_id: str, *, var_dir: Path | None = None) -> RunConfig:
    """The `RunConfig` §P6.1 stored in `runs` when the thread was first run."""
    from roc.harness.db import open_harness_db

    settings = get_settings()
    base_var_dir = var_dir or settings.var_dir
    conn = open_harness_db(base_var_dir)
    try:
        row = conn.execute(
            "SELECT run_config_json FROM runs WHERE thread_id = ?", (thread_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise NoSuchRun(thread_id)
    return RunConfig.model_validate_json(row["run_config_json"])


class Runner:
    def __init__(
        self,
        deps: HarnessDeps,
        *,
        on_node: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.deps = deps
        self.on_node = on_node
        self._script_index = 0

    # -- graph plumbing ---------------------------------------------------

    def _checkpoint_path(self) -> Path:
        return self.deps.var_dir / "checkpoints.db"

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

    def _checkpoints_in_postgres(self) -> str | None:
        """The DSN to checkpoint into, or None for the SQLite file (ADR 0009).

        An eval run keeps its checkpoints local whatever `ROC_DATABASE_URL` says, for the
        same reason its harness store does: I10 gives every run its own isolated state, and
        80 matrix runs sharing one checkpoint table is not that.
        """
        if self.deps.run_cfg.run_set_id is not None:
            return None
        return get_settings().database_url or None

    @contextmanager
    def _checkpointer(self) -> Iterator[Any]:
        """One checkpointer for one graph interaction, on whichever backend is configured.

        §9.8.5: each interaction opens its own connection, so a crash mid-invoke leaves
        nothing but the last *committed* checkpoint behind. That is also what makes a resume
        from a *different* container possible once the checkpoints live in Postgres — the
        SQLite file is on one machine's disk; the Postgres table is not.
        """
        dsn = self._checkpoints_in_postgres()
        if not dsn:
            with SqliteSaver.from_conn_string(str(self._checkpoint_path())) as saver:
                yield saver
            return

        import psycopg
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row

        # Not `PostgresSaver.from_conn_string`: that hardcodes `prepare_threshold=0`, which
        # prepares every statement on first use and breaks behind a transaction-mode pooler
        # (the next transaction gets a different server connection and the prepared statement
        # is gone). Building the connection here keeps the deployment working on either of
        # Supabase's pooler ports rather than depending on which one was pasted.
        with psycopg.connect(
            dsn, autocommit=True, prepare_threshold=None, row_factory=dict_row
        ) as conn:
            pg_saver = PostgresSaver(conn)
            _ensure_checkpoint_tables(pg_saver, dsn)
            yield pg_saver

    def _with_graph(self, fn: Callable[[Any], Any]) -> Any:
        with self._checkpointer() as saver:
            compiled = build_graph(self.deps).compile(checkpointer=saver)
            return fn(compiled)

    def _invoke(self, payload: Any) -> None:
        config = self._config()

        def go(graph: Any) -> None:
            for chunk in graph.stream(payload, config, stream_mode="updates", durability="sync"):
                if not isinstance(chunk, dict):  # pragma: no cover - defensive
                    continue
                for node, update in chunk.items():
                    if node == "__interrupt__" or self.on_node is None:
                        continue
                    self.on_node(str(node), update if isinstance(update, dict) else {})

        self._with_graph(go)

    def _snapshot(self) -> Any:
        return self._with_graph(lambda graph: graph.get_state(self._config()))

    # -- the `runs` table (§P6.1) ------------------------------------------

    def _ensure_run_row(self) -> None:
        now = datetime.now(UTC).isoformat()
        cfg = self.deps.run_cfg
        self.deps.conn.execute(
            "INSERT OR IGNORE INTO runs "
            "(thread_id, run_id, run_config_json, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (cfg.thread_id, cfg.run_id, cfg.model_dump_json(), "RUNNING", now, now),
        )
        self.deps.conn.commit()

    def _set_run_status(self, status: str) -> None:
        self.deps.conn.execute(
            "UPDATE runs SET status = ?, updated_at = ? WHERE thread_id = ?",
            (status, datetime.now(UTC).isoformat(), self.deps.run_cfg.thread_id),
        )
        self.deps.conn.commit()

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
        """Fresh start: a new thread, from `intake`."""
        self._ensure_run_row()
        return self._drive(self._initial_state())

    def resume(self) -> RunResult:
        """§9.8.5's `resume`: pick up an existing thread after a crash, a restart, or a pause
        for human approval — without resending the state the checkpoint already has."""
        snapshot = self._snapshot()
        if not snapshot.next:  # already at a terminal node; nothing left to drive
            return self._result(dict(snapshot.values))

        pending = [i for task in snapshot.tasks for i in task.interrupts]
        if pending:
            request = dict(pending[0].value)
            decision = self.deps.approvals.get_decision(str(request["approval_id"]))
            if decision is None:
                return RunResult(
                    self.deps.run_cfg, RunStatus.AWAITING_APPROVAL, dict(snapshot.values)
                )
            first_payload: Any = Command(resume=decision.model_dump(mode="json"))
        else:
            first_payload = None  # re-runs the in-flight node from its last checkpoint

        return self._drive(first_payload)

    def decide(self, approval_id: str, decision: ApprovalDecision) -> RunResult:
        """§9.8.5's `decide`: record first (I9), then resume the thread the decision belongs to.

        Recording before resuming means a second `roc approve` on an already-decided approval
        is a no-op (`record_decision` only transitions pending -> decided once) and a crash
        between the two still leaves the decision durably in the `approvals` table for the next
        `roc resume` to pick up.
        """
        request = self.deps.approvals.pending_for(self.deps.run_cfg.thread_id)
        ctx = RunCtx(
            run_id=self.deps.run_cfg.run_id,
            thread_id=self.deps.run_cfg.thread_id,
            incident_id=self.deps.run_cfg.incident_id,
            plan_id=str(request.plan_id) if request else "",
            approval_id=approval_id,
            runbook_id=str(request.runbook_id) if request else "",
        )
        # The decision is recorded *before* the graph resumes, so it would otherwise land
        # outside every root span — its `approval.decision` span would be stamped with no
        # `roc.run_id` and written to the wrong file, and the run could never be fully traced
        # (§9.12.4). It gets its own root span for this invocation; `_drive` then opens the
        # one the resumed graph work hangs off.
        self._init_tracing()
        try:
            with telemetry.run_span(self.deps.run_cfg):
                self.deps.approvals.record_decision(decision, ctx)
        finally:
            telemetry.flush()
        return self.resume()

    def _init_tracing(self) -> None:
        """Set up tracing for one runner invocation (§9.12.1).

        Three run-scoped decisions live here rather than in `telemetry`:

        * the Phoenix project — eval runs (the ones carrying a `run_set_id`) go to
          `observability.eval_project`, interactive runs to `observability.project`;
        * `off` is upgraded to `jsonl` for an eval run, because a run set is the evidence the
          gate's `trace_completeness` criterion is computed from (§9.13.4) — an untraced eval
          run would quietly report 0 rather than fail loudly, and the run set would be
          unfalsifiable. Interactive runs honour `ROC_TRACING=off` exactly;
        * an eval run's JSONL goes to *its own* var dir, next to the `world.db` and
          `harness.db` it is checked against (I10), instead of pooling every run set's
          traces in the shared `var/traces`.
        """
        settings = get_settings()
        obs = self.deps.config.observability
        is_eval = self.deps.run_cfg.run_set_id is not None
        if is_eval:
            settings = settings.model_copy(
                update={
                    "var_dir": self.deps.var_dir,
                    "tracing": "jsonl" if settings.tracing == "off" else settings.tracing,
                }
            )
        telemetry.init_tracing(settings, project=obs.eval_project if is_eval else obs.project)

    def _drive(self, first_payload: Any) -> RunResult:
        self._init_tracing()
        try:
            with telemetry.run_span(self.deps.run_cfg):
                payload = first_payload
                # One pass per approval round: the plan/approval loop is bounded by
                # max_plan_attempts, and each rejection raises a fresh request.
                for _ in range(self.deps.config.run.max_plan_attempts + 2):
                    self._invoke(payload)
                    snapshot = self._snapshot()
                    pending = [i for task in snapshot.tasks for i in task.interrupts]
                    if not pending:
                        break
                    request = dict(pending[0].value)
                    decision = self._decide(request)
                    if decision is None:
                        self._set_run_status(RunStatus.AWAITING_APPROVAL.value)
                        return RunResult(
                            self.deps.run_cfg,
                            RunStatus.AWAITING_APPROVAL,
                            dict(snapshot.values),
                        )
                    self._record(decision, request)
                    payload = Command(resume=decision.model_dump(mode="json"))
        finally:
            telemetry.flush()

        return self._result(dict(self._snapshot().values))

    def _result(self, state: dict[str, Any]) -> RunResult:
        status = self._final_status(state)
        self._set_run_status(status.value)
        return RunResult(self.deps.run_cfg, status, state)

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
    disable_mechanism: Literal["retry", "breaker", "repair", "fallback"] | None = None,
    prompts: str | None = None,
    seed: int = 1,
    run_set_id: str | None = None,
    cell: str | None = None,
    repeat: int = 0,
    var_dir: Path | None = None,
    on_node: Callable[[str, dict[str, Any]], None] | None = None,
) -> RunResult:
    """Build deps for one isolated run, drive it to a terminal (or paused) state, and clean up.

    `run_set_id`/`cell`/`repeat` are recorded on the `RunConfig` (and so in `runs.jsonl`,
    P9.3) but otherwise inert here — the eval matrix is the only caller that passes them.
    """
    run_cfg = make_run_config(
        scenario_id,
        approver=approver,
        llm_mode=llm_mode,
        faults=faults,
        healing=healing,
        disable_mechanism=disable_mechanism,
        prompts=prompts,
        seed=seed,
        run_set_id=run_set_id,
        cell=cell,
        repeat=repeat,
    )
    deps = build_deps(run_cfg, var_dir=var_dir)
    try:
        return Runner(deps, on_node=on_node).run()
    finally:
        deps.close()


def resume_run(
    thread_id: str,
    *,
    var_dir: Path | None = None,
    on_node: Callable[[str, dict[str, Any]], None] | None = None,
) -> RunResult:
    """Rebuild `HarnessDeps` from the thread's stored `RunConfig` and resume it — the whole
    point being that the caller (a fresh `roc resume` process) need not have kept anything."""
    run_cfg = load_run_config(thread_id, var_dir=var_dir)
    deps = build_deps(run_cfg, var_dir=var_dir)
    try:
        return Runner(deps, on_node=on_node).resume()
    finally:
        deps.close()


def decide_approval(
    approval_id: str,
    decision: Literal["approved", "rejected"],
    *,
    approver: str,
    comment: str | None = None,
    var_dir: Path | None = None,
) -> RunResult:
    """`roc approve`/`roc reject`: find the thread an approval belongs to, record the decision,
    and resume it — all from a process that only ever saw the approval id."""
    from roc.harness.db import open_harness_db

    settings = get_settings()
    base_var_dir = var_dir or settings.var_dir
    lookup_conn = open_harness_db(base_var_dir)
    try:
        from roc.harness.approvals import ApprovalsStore

        thread_id = ApprovalsStore(lookup_conn).thread_of(approval_id)
    finally:
        lookup_conn.close()
    if thread_id is None:
        raise NoSuchRun(approval_id)

    run_cfg = load_run_config(thread_id, var_dir=var_dir)
    deps = build_deps(run_cfg, var_dir=var_dir)
    try:
        return Runner(deps).decide(
            approval_id,
            ApprovalDecision(
                approval_id=approval_id,
                decision=decision,
                approver=approver,
                comment=comment,
                decided_at=datetime.now(UTC),
            ),
        )
    finally:
        deps.close()
