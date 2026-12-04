"""Runbooks: loader, validator and the argument-constraint DSL (§9.4, frozen after P2).

A runbook file is Markdown with YAML front matter (between the first two ``---`` lines);
the front matter drives validation, the body is prose fed to the ``plan`` prompt.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from roc.domain.enums import RootCause, ToolKind
from roc.domain.plan import PlanValidation
from roc.mockenv.registry import REGISTRY, UnknownToolError

DEFAULT_RUNBOOKS_DIR = Path("data/runbooks")


class RunbookError(Exception):
    pass


# --------------------------------------------------------------------------- front-matter models


class RunbookStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["check", "action"]
    tool: str
    required: bool = True
    args: dict[str, dict[str, Any]] = Field(default_factory=dict)
    until: dict[str, Any] | None = None
    wait: dict[str, Any] | None = None


class VerificationTemplate(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: str
    when: str | None = None
    for_each_action: str | None = None


class Runbook(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^RB-\d{2}$")
    title: str
    root_cause: RootCause
    risk: Literal["low", "medium", "high"]
    symptoms: list[str]
    steps: list[RunbookStep] = Field(min_length=1)
    verification: list[VerificationTemplate] = Field(min_length=1)
    rollback: str
    escalate_if: list[str]
    body: str


# --------------------------------------------------------------------------- loading


def load_runbook(path: Path) -> Runbook:
    text = path.read_text(encoding="utf-8")
    parts = text.split("---", 2)
    if not text.startswith("---") or len(parts) < 3:
        raise RunbookError(f"{path}: missing YAML front matter (expected two '---' delimiters)")
    front = yaml.safe_load(parts[1])
    if not isinstance(front, dict):
        raise RunbookError(f"{path}: front matter did not parse to a mapping")
    body = parts[2].strip("\n")
    try:
        return Runbook.model_validate({**front, "body": body})
    except Exception as exc:
        raise RunbookError(f"{path}: {exc}") from exc


def load_all_runbooks(directory: Path = DEFAULT_RUNBOOKS_DIR) -> dict[str, Runbook]:
    runbooks: dict[str, Runbook] = {}
    for path in sorted(directory.glob("RB-*.md")):
        rb = load_runbook(path)
        if rb.id in runbooks:
            raise RunbookError(f"duplicate runbook id: {rb.id}")
        if rb.id != path.stem:
            raise RunbookError(f"{path}: id {rb.id!r} does not match filename")
        runbooks[rb.id] = rb
    return runbooks


def validate_runbook(rb: Runbook) -> list[str]:
    """Structural checks beyond what Pydantic already enforces. Returns a list of errors."""
    errors: list[str] = []
    for i, step in enumerate(rb.steps):
        try:
            spec = REGISTRY[step.tool]
        except KeyError:
            errors.append(f"{rb.id} step {i}: unknown tool {step.tool!r}")
            continue
        expected_kind = ToolKind.READ if step.kind == "check" else ToolKind.WRITE
        if spec.kind is not expected_kind:
            errors.append(
                f"{rb.id} step {i}: {step.kind} step uses a {spec.kind.value} tool {step.tool!r}"
            )
        if step.kind == "check" and step.until is None:
            errors.append(f"{rb.id} step {i}: check step missing 'until'")
    if not any(step.required for step in rb.steps):
        errors.append(f"{rb.id}: no required steps")
    return errors


def validate_all(directory: Path = DEFAULT_RUNBOOKS_DIR) -> dict[str, list[str]]:
    runbooks = load_all_runbooks(directory)
    return {rb_id: validate_runbook(rb) for rb_id, rb in runbooks.items()}


# ------------------------------------------------------------------- arg constraint DSL (§9.4.2)


def resolve_path(state: dict[str, Any], path: str) -> Any:
    """Resolve a dotted path like ``alert.job_id`` or ``diagnosis.affected.source``."""
    value: Any = state
    for part in path.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        else:
            return None
    return value


def _get_nested(args: dict[str, Any], dotted_key: str) -> tuple[bool, Any]:
    """Resolve a (possibly dotted, e.g. ``params.chunk_size``) arg key. Returns
    ``(present, value)`` so a present-but-``None`` value isn't mistaken for "missing"."""
    value: Any = args
    for part in dotted_key.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        else:
            return False, None
    return True, value


_WHERE_SUFFIXES: dict[str, Callable[[Any, Any], bool]] = {
    "_ne": lambda a, b: bool(a != b),
    "_in": lambda a, b: bool(a in b),
    "_gte": lambda a, b: a is not None and a >= b,
    "_lte": lambda a, b: a is not None and a <= b,
}


def _matches_where(record: dict[str, Any], where: dict[str, Any]) -> bool:
    for key, expected in where.items():
        for suffix, op in _WHERE_SUFFIXES.items():
            if key.endswith(suffix):
                field = key[: -len(suffix)]
                if not op(record.get(field), expected):
                    return False
                break
        else:
            if record.get(key) != expected:
                return False
    return True


# Tools whose result is a list to flatten, one evidence/confirm record per item (§9.4.2);
# every other tool yields its whole result dict as a single record.
LIST_RESULT_FIELD: dict[str, str] = {
    "list_db_sessions": "sessions",
    "get_recent_changes": "changes",
    "get_dependency_status": "upstream",
}


def _evidence_records(evidence: list[dict[str, Any]], tool: str) -> list[dict[str, Any]]:
    """Evidence.data holds the validated tool result (§9.4.2). For single-record tools the
    call's own args (e.g. ``endpoint``, ``source``) are merged in — the result alone often
    does not echo back the identifier that was queried."""
    records: list[dict[str, Any]] = []
    field = LIST_RESULT_FIELD.get(tool)
    for e in evidence:
        if e.get("tool") != tool or not e.get("ok", True):
            continue
        data = e.get("data", {})
        if field:
            records.extend(data.get(field, []))
        else:
            records.append({**e.get("args", {}), **data})
    return records


def _fill_template(args: dict[str, Any], value: str) -> str:
    out = value
    for key, v in args.items():
        out = out.replace(f"{{{{ step.args.{key} }}}}", str(v))
    return out


def check_arg_constraint(
    *,
    constraint: dict[str, Any],
    value: Any,
    state: dict[str, Any],
    step_args: dict[str, Any],
    confirm_reader: "Any" = None,
) -> str | None:
    """Return an error message, or ``None`` if ``value`` satisfies ``constraint``."""
    if "ref" in constraint:
        expected = resolve_path(state, constraint["ref"])
        if str(value) != str(expected):
            return f"expected {constraint['ref']}={expected!r}, got {value!r}"
    if "equals" in constraint and value != constraint["equals"]:
        return f"expected {constraint['equals']!r}, got {value!r}"
    if "enum" in constraint and value not in constraint["enum"]:
        return f"{value!r} not in {constraint['enum']!r}"
    if "range" in constraint:
        lo, hi = constraint["range"]
        if not (lo <= value <= hi):
            return f"{value!r} not in range [{lo}, {hi}]"
    if "evidence" in constraint:
        spec = constraint["evidence"]
        tools = spec["tool"] if isinstance(spec["tool"], list) else [spec["tool"]]
        records: list[dict[str, Any]] = []
        for tool in tools:
            records.extend(_evidence_records(state.get("evidence", []), tool))
        where = spec.get("where", {})
        matching = [r for r in records if _matches_where(r, where)]
        if not matching and "confirm" in spec and confirm_reader is not None:
            confirm = spec["confirm"]
            confirm_args = {
                k: _fill_template(step_args, v) if isinstance(v, str) else v
                for k, v in confirm.get("args", {}).items()
            }
            result = confirm_reader(confirm["tool"], confirm_args)
            matching = [
                r
                for r in _flatten_result(confirm["tool"], confirm_args, result)
                if _matches_where(r, where)
            ]
        if not any(r.get(spec["field"]) == value for r in matching):
            return (
                f"no evidence/confirm record of {tools} with "
                f"{spec['field']}={value!r} matching {where}"
            )
    return None


def _flatten_result(
    tool: str, call_args: dict[str, Any], result: dict[str, Any]
) -> list[dict[str, Any]]:
    field = LIST_RESULT_FIELD.get(tool)
    if field:
        return list(result.get(field, []))
    return [{**call_args, **result}]


# ------------------------------------------------------------------ step alignment + match_plan


def align_steps(
    plan_steps: list[dict[str, Any]], runbook: Runbook
) -> list[tuple[dict[str, Any], RunbookStep]]:
    """Greedily align plan steps to runbook steps in order (§9.4.2 rule 2): required steps must
    all be present in order; optional steps may be skipped; no extra steps are allowed."""
    aligned: list[tuple[dict[str, Any], RunbookStep]] = []
    rb_idx = 0
    for p in plan_steps:
        while rb_idx < len(runbook.steps) and not (
            runbook.steps[rb_idx].kind == p.get("kind")
            and runbook.steps[rb_idx].tool == p.get("tool")
        ):
            if runbook.steps[rb_idx].required:
                rb_step_desc = f"{runbook.steps[rb_idx].kind} {runbook.steps[rb_idx].tool}"
                raise RunbookError(
                    f"required step {rb_idx} ({rb_step_desc}) "
                    f"missing before step {p.get('kind')} {p.get('tool')!r}"
                )
            rb_idx += 1
        if rb_idx >= len(runbook.steps):
            raise RunbookError(
                f"extra step not in runbook {runbook.id}: {p.get('kind')} {p.get('tool')!r}"
            )
        aligned.append((p, runbook.steps[rb_idx]))
        rb_idx += 1
    for remaining in runbook.steps[rb_idx:]:
        if remaining.required:
            raise RunbookError(f"required step missing: {remaining.kind} {remaining.tool}")
    return aligned


def match_plan(
    plan_steps: list[dict[str, Any]],
    runbook: Runbook,
    state: dict[str, Any],
    *,
    confirm_reader: "Any" = None,
) -> PlanValidation:
    """Validate a plan against its runbook (§9.4.2). Never raises on a bad *plan* — only a
    malformed call (wrong types) escapes as an exception."""
    errors: list[str] = []
    write_step_indexes: list[int] = []

    try:
        aligned = align_steps(plan_steps, runbook)
    except RunbookError as exc:
        return PlanValidation(ok=False, errors=[str(exc)], write_step_indexes=[])

    for i, (p, rb_step) in enumerate(aligned):
        tool = str(p.get("tool"))
        args = p.get("args", {})
        if rb_step.kind == "action":
            write_step_indexes.append(i)

        try:
            spec = REGISTRY[tool]
        except (KeyError, UnknownToolError):
            errors.append(f"step {i}: unknown tool {tool!r}")
            continue

        unknown_keys = set(args) - set(spec.args_model.model_fields)
        if unknown_keys:
            errors.append(f"step {i}: unknown arg key(s) {sorted(unknown_keys)}")

        for key, constraint in rb_step.args.items():
            present, value = _get_nested(args, key)
            if not present:
                errors.append(f"step {i}: missing required arg {key!r}")
                continue
            err = check_arg_constraint(
                constraint=constraint,
                value=value,
                state=state,
                step_args=args,
                confirm_reader=confirm_reader,
            )
            if err:
                errors.append(f"step {i}: arg {key!r} invalid: {err}")

        try:
            spec.args_model.model_validate(args)
        except Exception as exc:
            errors.append(f"step {i}: args do not validate against {tool}'s schema: {exc}")

    return PlanValidation(ok=not errors, errors=errors, write_step_indexes=write_step_indexes)
