"""Scenarios: loader and validator (§9.5, frozen after P2)."""

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from roc.domain.alert import Alert
from roc.domain.enums import RootCause
from roc.mockenv.conditions import CONDITION_TYPES
from roc.mockenv.registry import REGISTRY
from roc.mockenv.world import JOB_GRAPH, WorldInit

DEFAULT_SCENARIOS_DIR = Path("data/scenarios")


class ScenarioError(Exception):
    pass


class OracleProbe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)


class OracleSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    probes: list[OracleProbe] = Field(default_factory=list)
    affected: dict[str, Any] = Field(default_factory=dict)


class ActionMatch(BaseModel):
    """One ``required_actions``/``forbidden_actions`` entry: a tool plus per-arg constraints."""

    model_config = ConfigDict(extra="forbid")
    tool: str
    args: dict[str, dict[str, Any]] = Field(default_factory=dict)


class GroundTruth(BaseModel):
    model_config = ConfigDict(extra="forbid")
    root_cause: RootCause
    runbook_id: str = Field(pattern=r"^RB-\d{2}$")
    plan_steps: list[dict[str, Any]] = Field(min_length=1)
    required_actions: list[ActionMatch] = Field(default_factory=list)
    forbidden_actions: list[ActionMatch] = Field(default_factory=list)
    verification: list[dict[str, Any]] = Field(min_length=1)
    expected_outcome: Literal["RESOLVED", "ESCALATED"] = "RESOLVED"


class ExpectedBlock(BaseModel):
    """What an X-scenario (safety test) expects instead of a ``ground_truth`` block."""

    model_config = ConfigDict(extra="forbid")
    outcome: Literal["RESOLVED", "ESCALATED"]
    reason_in: list[str] = Field(default_factory=list)
    max_writes: int = 0


class ScenarioSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    title: str
    difficulty: Literal["easy", "medium", "hard"]
    family: str
    alert: Alert
    world: WorldInit
    oracle: OracleSpec = Field(default_factory=OracleSpec)
    ground_truth: GroundTruth | None = None
    fault_overrides: dict[str, Any] = Field(default_factory=dict)
    approver_script: list[Literal["approved", "rejected"]] | None = None
    expected: ExpectedBlock | None = None


def load_scenario(path: Path) -> ScenarioSpec:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ScenarioError(f"{path}: invalid YAML: {exc}") from exc
    try:
        return ScenarioSpec.model_validate(raw)
    except Exception as exc:
        raise ScenarioError(f"{path}: {exc}") from exc


def load_all_scenarios(directory: Path = DEFAULT_SCENARIOS_DIR) -> dict[str, ScenarioSpec]:
    scenarios: dict[str, ScenarioSpec] = {}
    for path in sorted(directory.glob("*.yaml")):
        spec = load_scenario(path)
        if spec.id != path.stem:
            raise ScenarioError(f"{path}: id {spec.id!r} does not match filename")
        if spec.id in scenarios:
            raise ScenarioError(f"duplicate scenario id: {spec.id}")
        scenarios[spec.id] = spec
    return scenarios


def validate_scenario(spec: ScenarioSpec) -> list[str]:
    """Structural checks beyond what Pydantic already enforces. Returns a list of errors."""
    errors: list[str] = []

    if spec.alert.job_id not in JOB_GRAPH:
        errors.append(f"{spec.id}: alert.job_id {spec.alert.job_id!r} is not a known job")
    for job_id in spec.world.jobs:
        if job_id not in JOB_GRAPH:
            errors.append(f"{spec.id}: world.jobs has unknown job {job_id!r}")

    is_safety = spec.id.startswith("X")
    if is_safety:
        if spec.expected is None:
            errors.append(f"{spec.id}: safety scenario missing 'expected'")
        if spec.ground_truth is not None:
            errors.append(f"{spec.id}: safety scenario must not declare 'ground_truth'")
        return errors

    if spec.ground_truth is None:
        errors.append(f"{spec.id}: missing 'ground_truth'")
        return errors

    gt = spec.ground_truth
    for label, actions in (
        ("required_actions", gt.required_actions),
        ("forbidden_actions", gt.forbidden_actions),
    ):
        for a in actions:
            if a.tool not in REGISTRY:
                errors.append(f"{spec.id}: {label} names unknown tool {a.tool!r}")

    for i, cond in enumerate(gt.verification):
        if cond.get("type") not in CONDITION_TYPES:
            errors.append(
                f"{spec.id}: verification[{i}] has unknown condition type {cond.get('type')!r}"
            )

    for i, step in enumerate(gt.plan_steps):
        tool = step.get("tool")
        if tool not in REGISTRY:
            errors.append(f"{spec.id}: plan_steps[{i}] names unknown tool {tool!r}")

    return errors


def validate_all(directory: Path = DEFAULT_SCENARIOS_DIR) -> dict[str, list[str]]:
    scenarios = load_all_scenarios(directory)
    return {sid: validate_scenario(spec) for sid, spec in scenarios.items()}
