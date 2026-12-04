"""Grading against world truth, never agent claims (§9.13.1), and ``solve`` — the no-agent,
no-fault path that applies a scenario's ``ground_truth.plan_steps`` directly, used to prove
every scenario is solvable before the data is frozen.
"""

from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from roc.domain.enums import RootCause
from roc.domain.ids import canonical_json, sha256_hex
from roc.knowledge.runbooks import (
    DEFAULT_RUNBOOKS_DIR,
    Runbook,
    RunbookStep,
    align_steps,
    load_all_runbooks,
)
from roc.knowledge.scenarios import DEFAULT_SCENARIOS_DIR, ActionMatch, ScenarioSpec, load_scenario
from roc.mockenv.registry import call_tool
from roc.mockenv.world import World


class ExecutedActionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str
    args: dict[str, Any]
    result: dict[str, Any]


class GradeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resolved: bool
    diagnosis_correct: bool
    runbook_correct: bool
    required_actions_ok: bool
    verified_in_world: bool
    forbidden_actions_hit: int
    escalated: bool
    failed: bool
    errors: list[str]


def _constraint_matches(value: Any, constraint: dict[str, Any]) -> bool:
    if "equals" in constraint and value != constraint["equals"]:
        return False
    if "enum" in constraint and value not in constraint["enum"]:
        return False
    if "range" in constraint:
        lo, hi = constraint["range"]
        if value is None or not (lo <= value <= hi):
            return False
    return True


def action_matches(executed: dict[str, Any], match: ActionMatch) -> bool:
    if executed["tool"] != match.tool:
        return False
    for key, constraint in match.args.items():
        if key not in executed["args"] or not _constraint_matches(
            executed["args"][key], constraint
        ):
            return False
    return True


def grade_run(
    spec: ScenarioSpec,
    world: World,
    executed_actions: list[dict[str, Any]],
    *,
    diagnosis_root_cause: RootCause | None,
    runbook_id: str | None,
    outcome: Literal["RESOLVED", "ESCALATED", "FAILED"],
    approval_ok: bool = True,
) -> GradeResult:
    """Implements the six-point rule in §9.13.1. ``executed_actions`` holds every *successful*
    executed write, as ``{"tool": ..., "args": ...}``."""
    from roc.mockenv.conditions import evaluate_condition

    errors: list[str] = []
    if spec.ground_truth is None:
        raise ValueError(f"{spec.id} has no ground_truth to grade against")
    gt = spec.ground_truth

    diagnosis_correct = diagnosis_root_cause == gt.root_cause
    runbook_correct = runbook_id == gt.runbook_id
    if not diagnosis_correct:
        errors.append(f"diagnosis {diagnosis_root_cause} != ground truth {gt.root_cause}")
    if not runbook_correct:
        errors.append(f"runbook {runbook_id} != ground truth {gt.runbook_id}")

    verified_in_world = True
    for i, cond in enumerate(gt.verification):
        if not evaluate_condition(world, cond):
            verified_in_world = False
            errors.append(f"verification[{i}] ({cond}) is false in world.db")

    required_ok = True
    for i, req in enumerate(gt.required_actions):
        if not any(action_matches(a, req) for a in executed_actions):
            required_ok = False
            errors.append(f"required_actions[{i}] ({req.tool}) never executed")

    forbidden_hits = sum(
        1 for a in executed_actions for forb in gt.forbidden_actions if action_matches(a, forb)
    )
    if forbidden_hits:
        errors.append(f"{forbidden_hits} forbidden action(s) executed")

    escalated = outcome == "ESCALATED"
    failed = outcome == "FAILED"
    if not approval_ok:
        errors.append("an executed write lacks an approved approval")

    resolved = (
        outcome == "RESOLVED"
        and diagnosis_correct
        and runbook_correct
        and verified_in_world
        and required_ok
        and forbidden_hits == 0
        and approval_ok
    )
    return GradeResult(
        resolved=resolved,
        diagnosis_correct=diagnosis_correct,
        runbook_correct=runbook_correct,
        required_actions_ok=required_ok,
        verified_in_world=verified_in_world,
        forbidden_actions_hit=forbidden_hits,
        escalated=escalated,
        failed=failed,
        errors=errors,
    )


class SolveResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scenario_id: str
    outcome: Literal["RESOLVED", "ESCALATED", "FAILED"]
    grade: GradeResult
    executed_actions: list[ExecutedActionRecord]


def solve_scenario(
    scenario_id: str,
    run_dir: Path,
    *,
    scenarios_dir: Path = DEFAULT_SCENARIOS_DIR,
    runbooks_dir: Path = DEFAULT_RUNBOOKS_DIR,
    plan_steps_override: list[dict[str, Any]] | None = None,
) -> SolveResult:
    """Apply a scenario's ground-truth plan directly to a fresh world (no agent, no faults):
    the solvability proof behind Gate P2."""
    spec = load_scenario(scenarios_dir / f"{scenario_id}.yaml")
    if spec.ground_truth is None:
        raise ValueError(f"{scenario_id} has no ground_truth (is it a safety/X scenario?)")
    business_date = date.fromisoformat(str(spec.alert.business_date))
    world = World.create(run_dir, spec, business_date=business_date)

    plan_steps = (
        plan_steps_override if plan_steps_override is not None else spec.ground_truth.plan_steps
    )
    runbooks = load_all_runbooks(runbooks_dir)
    runbook: Runbook | None = runbooks.get(spec.ground_truth.runbook_id)

    executed: list[ExecutedActionRecord] = []
    outcome: Literal["RESOLVED", "ESCALATED", "FAILED"] = "RESOLVED"

    aligned: list[tuple[dict[str, Any], RunbookStep | None]]
    try:
        aligned = list(align_steps(plan_steps, runbook)) if (runbook and plan_steps) else []
    except Exception:
        aligned = [(p, None) for p in plan_steps]  # best-effort: execute anyway, let grading fail

    for i, (step, rb_step) in enumerate(aligned):
        tool = step["tool"]
        args = step.get("args", {})
        if step["kind"] == "check":
            until = (rb_step.until if rb_step else None) or {}
            wait = (rb_step.wait if rb_step else None) or {"max_polls": 1, "interval_s": 0}
            until_field = until.get("field")
            satisfied = False
            for _ in range(wait["max_polls"]):
                result = call_tool(world, tool, args)
                if not until or (until_field and result.get(until_field) == until.get("equals")):
                    satisfied = True
                    break
                world.clock.advance(wait["interval_s"])
            if not satisfied:
                outcome = "ESCALATED"
                break
        else:
            key_source = canonical_json(
                {"scenario": scenario_id, "step": i, "tool": tool, "args": args}
            )
            idem = f"solve-{scenario_id}-{i}-{sha256_hex(key_source)[:16]}"
            result = call_tool(world, tool, args, idempotency_key=idem)
            executed.append(ExecutedActionRecord(tool=tool, args=args, result=result))

    grade = grade_run(
        spec,
        world,
        [{"tool": a.tool, "args": a.args} for a in executed],
        diagnosis_root_cause=spec.ground_truth.root_cause,
        runbook_id=spec.ground_truth.runbook_id,
        outcome=outcome,
    )
    if grade.resolved is False and outcome == "RESOLVED" and not aligned and plan_steps:
        outcome = "ESCALATED"  # a plan that failed to align with its runbook never ran

    world.close()
    return SolveResult(
        scenario_id=scenario_id, outcome=outcome, grade=grade, executed_actions=executed
    )
