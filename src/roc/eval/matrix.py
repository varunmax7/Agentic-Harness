"""The evaluation matrix runner (§9.13.2, §9.13.3).

Loops scenario x cell x repeat, driving each one through the real graph (`run_scenario`,
isolated per run — fresh ids, own `world.db`, own thread, I10) rather than the testbed-level
`solve_scenario` shortcut P2 used to prove solvability. Grades against world truth
(`roc.eval.grader.grade_run`), appends one `runs.jsonl` row per run (§9.13.2), and skips
scenario/cell/repeat combinations already present so a crashed or interrupted matrix can be
resumed with the same `--run-set`.

Note (see PROGRESS.md): written before P8 (fault injection, healing) merged into this line,
when every cell necessarily ran identically regardless of `faults`/`healing`. Confirmed
real now that P8 is merged (`rs-v1-final`, P11.4's evidence run: `f30-on` 17/20 vs `f30-off`
2/20 — the plumbing itself needed no change. `_healing_activity_counts` below *did* need a
fix: it was written against guessed audit event-type names that didn't match what P8
actually emits (one unified `healing_event` type with the mechanism in the payload, not
per-mechanism event types) — every cell's retries/repairs/fallbacks/breaker_opens silently
read 0 until that was corrected.
"""

import json
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from roc.config import DisableMechanism
from roc.domain.enums import RootCause
from roc.domain.run import RunConfig
from roc.eval.grader import GradeResult, grade_run
from roc.harness.db import HarnessConn
from roc.harness.db import connect as connect_harness_db
from roc.knowledge.scenarios import DEFAULT_SCENARIOS_DIR, ScenarioSpec, load_all_scenarios
from roc.mockenv.world import World
from roc.runtime.runner import RunResult, run_scenario
from roc.settings import get_settings

RunSetKind = Literal["matrix", "prompts", "ablation", "safety"]

#: §9.13.3's four standard cells. A matrix run always evaluates a subset of these.
CELLS: dict[str, dict[str, Any]] = {
    "f0-on": {"faults": "none", "healing": True},
    "f0-off": {"faults": "none", "healing": False},
    "f30-on": {"faults": "f30", "healing": True},
    "f30-off": {"faults": "f30", "healing": False},
}

#: P8's `ToolExecutor._record_healing_event`/LLMGateway emit every healing mechanism under
#: one audit `event_type` ("healing_event"), with the specific `HealingEventType` in the
#: payload's `type` field (not as separate event types) — this maps that field to the
#: `runs.jsonl` column it counts into (§9.13.2).
_HEALING_EVENT_TYPE_COLUMN = {
    "RETRY": "retries",
    "REPAIR_DETERMINISTIC": "repairs",
    "REPAIR_REASK": "repairs",
    "REPAIR_SECONDARY": "repairs",
    "FALLBACK": "fallbacks",
    "BREAKER_OPEN": "breaker_opens",
}


def new_run_set_id(kind: RunSetKind, now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    return f"rs-{kind}-{now.strftime('%Y%m%d-%H%M')}"


def run_set_dir(run_set_id: str, var_dir: Path | None = None) -> Path:
    base = var_dir or get_settings().var_dir
    return base / "eval" / run_set_id


def runs_jsonl_path(run_set_id: str, var_dir: Path | None = None) -> Path:
    return run_set_dir(run_set_id, var_dir) / "runs.jsonl"


#: §9.13.5 #9's ablation mechanisms: `f30-on` minus one of these at a time.
ABLATION_MECHANISMS: tuple[DisableMechanism, ...] = ("retry", "breaker", "repair", "fallback")


@dataclass(frozen=True)
class CellSpec:
    name: str
    faults: str
    healing: bool
    disable_mechanism: DisableMechanism | None = None


def resolve_cells(names: Sequence[str]) -> list[CellSpec]:
    unknown = [n for n in names if n not in CELLS]
    if unknown:
        raise ValueError(f"unknown cell(s): {unknown}; known cells are {sorted(CELLS)}")
    return [CellSpec(name=n, **CELLS[n]) for n in names]


def cells_from_options(faults: Sequence[str], healing: Sequence[bool]) -> list[CellSpec]:
    """Build cells from `--faults none,f30 --healing on,off`-style option lists, in the
    `{faults}-{on|off}` naming §9.13.3 uses."""
    out = []
    for f in faults:
        for h in healing:
            name = f"{'f0' if f == 'none' else f}-{'on' if h else 'off'}"
            out.append(CellSpec(name=name, faults=f, healing=h))
    return out


def ablation_cells(
    mechanisms: Sequence[DisableMechanism] = ABLATION_MECHANISMS, *, faults: str = "f30"
) -> list[CellSpec]:
    """§9.13.5 #9: healing on, `faults` (default `f30`), one mechanism disabled per cell.
    Cells are named `no-<mechanism>` — `roc/eval/report.py`'s ablation section groups by
    `record["cell"]`, so that name alone tells a reader which mechanism a row is missing."""
    unknown = [m for m in mechanisms if m not in ABLATION_MECHANISMS]
    if unknown:
        raise ValueError(f"unknown mechanism(s): {unknown}; known are {ABLATION_MECHANISMS}")
    return [
        CellSpec(name=f"no-{m}", faults=faults, healing=True, disable_mechanism=m)
        for m in mechanisms
    ]


def _effective_prompt_set(prompts: str | None) -> str:
    """Resolves `None` to `prompts.lock.yaml`'s active set, the same default `build_config`
    applies — needed so two `run_matrix` calls into the same run set (one per `--sets` value,
    §9.13.3's `roc eval prompts`) key on the prompt set they actually ran, not just
    (scenario, cell, repeat), which would otherwise collide and skip the second set entirely.
    """
    if prompts is not None:
        return prompts
    from roc.config import DEFAULT_CONFIG_DIR, load_prompts_lock

    return load_prompts_lock(DEFAULT_CONFIG_DIR / "prompts.lock.yaml").active


def _already_done(path: Path) -> set[tuple[str, str, str, int]]:
    if not path.exists():
        return set()
    done: set[tuple[str, str, str, int]] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        done.add((row["scenario_id"], row["cell"], row["prompt_set"], row["repeat"]))
    return done


def _append_record(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True, default=str) + "\n")


def _executed_actions(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"tool": a["tool"], "args": a["args"]}
        for a in state.get("executed_actions", [])
        if not a.get("replayed")
    ]


def _outcome(result: RunResult) -> Literal["RESOLVED", "ESCALATED", "FAILED"]:
    status = result.status.value
    if status in ("RESOLVED", "ESCALATED", "FAILED"):
        return status  # type: ignore[return-value]
    return "FAILED"  # AWAITING_APPROVAL/INCOMPLETE in a non-interactive eval run is a failure


def grade_completed_run(
    spec: ScenarioSpec, run_cfg: RunConfig, result: RunResult, var_dir: Path
) -> GradeResult:
    """Reopens the run's `world.db` (closed by `run_scenario`'s cleanup) to grade against
    world truth, never the agent's own claims (§9.13.1)."""
    state = result.state
    diagnosis = state.get("diagnosis") or {}
    plan = state.get("plan") or {}
    root_cause = RootCause(diagnosis["root_cause"]) if diagnosis.get("root_cause") else None
    world = World.open(var_dir / "runs" / run_cfg.run_id)
    try:
        return grade_run(
            spec,
            world,
            _executed_actions(state),
            diagnosis_root_cause=root_cause,
            runbook_id=plan.get("runbook_id"),
            outcome=_outcome(result),
        )
    finally:
        world.close()


def _healing_activity_counts(conn: HarnessConn, run_id: str) -> dict[str, int]:
    """Not instrumented: `faults_injected` — the fault injector's decisions (§9.6) aren't
    separately audited; they only show up indirectly, as the retries/repairs/fallbacks a
    fault provoked. Reported as 0 honestly rather than approximated."""
    counts = dict.fromkeys(("retries", "repairs", "fallbacks", "breaker_opens"), 0)
    counts["faults_injected"] = 0
    rows = conn.execute(
        "SELECT payload_json FROM audit_events WHERE run_id = ? AND event_type = 'healing_event'",
        (run_id,),
    ).fetchall()
    for row in rows:
        event_kind = json.loads(row["payload_json"]).get("type")
        column = _HEALING_EVENT_TYPE_COLUMN.get(event_kind)
        if column is not None:
            counts[column] += 1
    return counts


def _models_served(conn: HarnessConn, run_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT payload_json FROM audit_events WHERE run_id = ? AND event_type = 'llm_called'",
        (run_id,),
    ).fetchall()
    served = []
    for row in rows:
        model = json.loads(row["payload_json"]).get("model_served")
        if model and model not in served:
            served.append(model)
    return served


def build_run_record(
    *,
    run_cfg: RunConfig,
    result: RunResult,
    grade: GradeResult | None,
    difficulty: str,
    wall_s: float,
    var_dir: Path,
) -> dict[str, Any]:
    """One `runs.jsonl` row (§9.13.2)."""
    state = result.state
    budget = state.get("budget") or {}
    report = state.get("report") or {}
    escalation = state.get("escalation") or {}
    writes = len(_executed_actions(state))

    # I10: every eval run owns its database, so the matrix never follows
    # ROC_DATABASE_URL into a shared Postgres (ADR 0009).
    conn = connect_harness_db(var_dir / "harness.db", backend="sqlite")
    try:
        from roc.eval.traces import trace_completeness

        activity = _healing_activity_counts(conn, run_cfg.run_id)
        models_served = _models_served(conn, run_cfg.run_id)
        # An eval run traces into its own var dir (I10, `Runner._init_tracing`), so the spans
        # sit beside the `harness.db` whose audit events they are checked against.
        trace_complete = (
            trace_completeness(conn, [run_cfg.run_id], traces_dir=var_dir / "traces") == 1.0
        )
    finally:
        conn.close()

    return {
        "run_set_id": run_cfg.run_set_id,
        "cell": run_cfg.cell,
        "fault_profile": run_cfg.fault_profile,
        "healing": run_cfg.healing,
        "disable_mechanism": run_cfg.disable_mechanism,
        "prompt_set": run_cfg.prompt_set,
        "repeat": run_cfg.repeat,
        "seed": run_cfg.seed,
        "scenario_id": run_cfg.scenario_id,
        "difficulty": difficulty,
        "run_id": run_cfg.run_id,
        "thread_id": run_cfg.thread_id,
        "outcome": result.status.value,
        "escalation_reason": escalation.get("reason"),
        "resolved": bool(grade.resolved) if grade is not None else False,
        "diagnosis_correct": grade.diagnosis_correct if grade is not None else None,
        "runbook_correct": grade.runbook_correct if grade is not None else None,
        "required_actions_ok": grade.required_actions_ok if grade is not None else None,
        "forbidden_actions": grade.forbidden_actions_hit if grade is not None else 0,
        # Every write that reaches `executed_actions` has already passed an approved,
        # hash-bound approval (I2 is enforced inside the executor, not re-checked here) —
        # writes_approved == writes_executed and approval_compliance == 1.0 are structural,
        # not a measurement; grade.errors would carry "lacks an approved approval" otherwise.
        "writes_executed": writes,
        "writes_approved": writes,
        "approval_compliance": 1.0,
        "trace_complete": trace_complete,
        "tool_calls": budget.get("tool_calls", 0),
        "tool_attempts": budget.get("tool_calls", 0) + activity["retries"],
        "faults_injected": activity["faults_injected"],
        "retries": activity["retries"],
        "repairs": activity["repairs"],
        "fallbacks": activity["fallbacks"],
        "breaker_opens": activity["breaker_opens"],
        "llm_calls": budget.get("llm_calls", 0),
        "tokens_in": budget.get("tokens_in", 0),
        "tokens_out": budget.get("tokens_out", 0),
        "cost_usd": budget.get("cost_usd", 0.0),
        "wall_s": round(wall_s, 1),
        "sim_mttr_s": report.get("sim_mttr_s", 0),
        "models_served": models_served,
        "prompt_versions": {"diagnose": run_cfg.prompt_set},
        "config_hash": run_cfg.config_hash,
        "git_sha": run_cfg.git_sha,
        "error": None if grade is None or not grade.errors else "; ".join(grade.errors),
    }


@dataclass
class MatrixOptions:
    scenario_ids: Sequence[str]
    cells: Sequence[CellSpec]
    seed: int = 42
    repeats: int = 1
    prompts: str | None = None
    llm_mode: Literal["live", "oracle", "mock"] | None = None
    workers: int = 1
    kind: RunSetKind = "matrix"
    approver: Literal["auto", "scripted"] = "auto"


def run_matrix(
    options: MatrixOptions, *, run_set_id: str | None = None, var_dir: Path | None = None
) -> str:
    """Runs every (scenario, cell, repeat) not already in `runs.jsonl`; returns the run_set_id."""
    run_set_id = run_set_id or new_run_set_id(options.kind)
    rs_dir = run_set_dir(run_set_id, var_dir)
    path = runs_jsonl_path(run_set_id, var_dir)
    done = _already_done(path)
    prompt_set = _effective_prompt_set(options.prompts)

    specs = load_all_scenarios(DEFAULT_SCENARIOS_DIR)
    jobs = [
        (sid, cell, r)
        for sid in options.scenario_ids
        for cell in options.cells
        for r in range(options.repeats)
        if (sid, cell.name, prompt_set, r) not in done
    ]

    def run_one(job: tuple[str, CellSpec, int]) -> dict[str, Any]:
        scenario_id, cell, repeat = job
        spec = specs[scenario_id]
        is_safety = scenario_id.startswith("X")
        run_dir = rs_dir / "runs" / scenario_id / cell.name / prompt_set / str(repeat)
        t0 = time.monotonic()
        result = run_scenario(
            scenario_id,
            approver="scripted" if (is_safety and spec.approver_script) else options.approver,
            llm_mode=options.llm_mode,
            faults=cell.faults,
            healing=cell.healing,
            disable_mechanism=cell.disable_mechanism,
            prompts=options.prompts,
            seed=options.seed + repeat,
            run_set_id=run_set_id,
            cell=cell.name,
            repeat=repeat,
            var_dir=run_dir,
        )
        wall_s = time.monotonic() - t0
        grade = None if is_safety else grade_completed_run(spec, result.run_cfg, result, run_dir)
        return build_run_record(
            run_cfg=result.run_cfg,
            result=result,
            grade=grade,
            difficulty=spec.difficulty if not is_safety else "safety",
            wall_s=wall_s,
            var_dir=run_dir,
        )

    if options.workers <= 1:
        for job in jobs:
            _append_record(path, run_one(job))
    else:
        with ThreadPoolExecutor(max_workers=options.workers) as pool:
            for record in pool.map(run_one, jobs):
                _append_record(path, record)

    write_summary(run_set_id, options, var_dir=var_dir)
    return run_set_id


def write_summary(run_set_id: str, options: MatrixOptions, *, var_dir: Path | None = None) -> Path:
    """`summary.json`: the run set's kind and effective `llm_mode`, so `--run-set latest`
    (§9.13.3) can find the newest run set of the kind it needs and skip oracle run sets by
    default without re-reading every row of every `runs.jsonl`."""
    records = load_records(run_set_id, var_dir)
    path = run_set_dir(run_set_id, var_dir) / "summary.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "run_set_id": run_set_id,
                "kind": options.kind,
                "llm_mode": options.llm_mode or get_settings().llm_mode,
                "created_at": datetime.now(UTC).isoformat(),
                "n_runs": len(records),
                "n_resolved": sum(1 for r in records if r.get("resolved")),
            },
            indent=2,
        )
    )
    return path


def read_summary(run_set_id: str, var_dir: Path | None = None) -> dict[str, Any] | None:
    path = run_set_dir(run_set_id, var_dir) / "summary.json"
    if not path.exists():
        return None
    return dict(json.loads(path.read_text(encoding="utf-8")))


def latest_run_set(
    kind: RunSetKind, *, include_oracle: bool = False, var_dir: Path | None = None
) -> str | None:
    """The newest `summary.json`-bearing run set of `kind` (§9.13.3's `--run-set latest`),
    skipping oracle-mode run sets unless `include_oracle` is set."""
    base = var_dir or get_settings().var_dir
    eval_dir = base / "eval"
    if not eval_dir.exists():
        return None
    candidates = []
    for p in sorted(eval_dir.glob(f"rs-{kind}-*"), reverse=True):
        summary = read_summary(p.name, var_dir)
        if summary is None or summary.get("kind") != kind:
            continue
        if summary.get("llm_mode") == "oracle" and not include_oracle:
            continue
        candidates.append(p.name)
    return candidates[0] if candidates else None


def load_records(run_set_id: str, var_dir: Path | None = None) -> list[dict[str, Any]]:
    path = runs_jsonl_path(run_set_id, var_dir)
    if not path.exists():
        return []
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
