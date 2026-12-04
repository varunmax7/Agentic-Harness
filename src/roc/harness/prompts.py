"""The prompt registry (§9.10.1, §P4.1).

Loads ``prompts/<id>/<ver>.yaml``, validates it, renders it with Jinja2 (``StrictUndefined``
so a missing variable is a hard error, never a silent blank), auto-injects
``output_schema_json`` and computes a deterministic ``prompt_hash``.
"""

import json
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, StrictUndefined
from pydantic import BaseModel, ConfigDict, Field

from roc.domain.diagnosis import Diagnosis
from roc.domain.evidence import TriageOutput
from roc.domain.ids import canonical_json, sha256_hex
from roc.domain.plan import PlanLLMOutput
from roc.domain.report import ReportNarrative

DEFAULT_PROMPTS_DIR = Path("prompts")

OUTPUT_SCHEMAS: dict[str, type[BaseModel]] = {
    "TriageOutput": TriageOutput,
    "Diagnosis": Diagnosis,
    "PlanLLMOutput": PlanLLMOutput,
    "ReportNarrative": ReportNarrative,
}


class PromptError(Exception):
    pass


class PromptModelParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    temperature: float
    max_tokens: int


class PromptFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    version: str
    description: str
    created: date
    author: str
    model_params: PromptModelParams
    output_schema: str
    inputs: list[str]
    system: str
    user: str
    changelog: list[str] = Field(default_factory=list)


class RenderedPrompt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    version: str
    prompt_hash: str
    model_params: PromptModelParams
    output_schema: str
    system: str
    user: str


def _env() -> Environment:
    env = Environment(undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)
    env.filters["tojson"] = lambda obj: json.dumps(obj, sort_keys=True, default=str)
    return env


_ENV = _env()


def output_schema_json(schema_name: str) -> str:
    if schema_name not in OUTPUT_SCHEMAS:
        raise PromptError(f"unknown output_schema: {schema_name!r}")
    return json.dumps(OUTPUT_SCHEMAS[schema_name].model_json_schema(), sort_keys=True)


def prompt_path(prompt_id: str, version: str, *, prompts_dir: Path = DEFAULT_PROMPTS_DIR) -> Path:
    return prompts_dir / prompt_id / f"{version}.yaml"


def load_prompt_file(
    prompt_id: str, version: str, *, prompts_dir: Path = DEFAULT_PROMPTS_DIR
) -> PromptFile:
    path = prompt_path(prompt_id, version, prompts_dir=prompts_dir)
    if not path.exists():
        raise PromptError(f"no prompt file at {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise PromptError(f"{path} did not parse to a mapping")
    try:
        return PromptFile.model_validate(raw)
    except Exception as exc:
        raise PromptError(f"{path}: {exc}") from exc


def prompt_hash(pf: PromptFile) -> str:
    return sha256_hex(canonical_json(pf.model_dump(mode="json")))


def list_prompt_files(prompts_dir: Path = DEFAULT_PROMPTS_DIR) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if not prompts_dir.exists():
        return out
    for id_dir in sorted(prompts_dir.iterdir()):
        if not id_dir.is_dir():
            continue
        for version_file in sorted(id_dir.glob("*.yaml")):
            out.append((id_dir.name, version_file.stem))
    return out


def render_prompt(
    prompt_id: str,
    version: str,
    variables: dict[str, Any],
    *,
    prompts_dir: Path = DEFAULT_PROMPTS_DIR,
) -> RenderedPrompt:
    pf = load_prompt_file(prompt_id, version, prompts_dir=prompts_dir)

    missing = [v for v in pf.inputs if v not in variables]
    if missing:
        raise PromptError(f"{prompt_id}@{version}: missing required input(s): {missing}")
    extra = set(variables) - set(pf.inputs)
    if extra:
        raise PromptError(f"{prompt_id}@{version}: unexpected variable(s) not in inputs: {extra}")

    ctx: dict[str, Any] = {**variables, "output_schema_json": output_schema_json(pf.output_schema)}
    try:
        system = _ENV.from_string(pf.system).render(**ctx)
        user = _ENV.from_string(pf.user).render(**ctx)
    except Exception as exc:
        raise PromptError(f"{prompt_id}@{version}: render error: {exc}") from exc

    return RenderedPrompt(
        id=pf.id,
        version=pf.version,
        prompt_hash=prompt_hash(pf),
        model_params=pf.model_params,
        output_schema=pf.output_schema,
        system=system,
        user=user,
    )
