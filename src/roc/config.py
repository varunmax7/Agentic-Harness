"""YAML → Pydantic configuration loading (implementation.md §9.2, §1.3).

Loads config/harness.yaml, config/faults.yaml, config/models.yaml and config/prompts.lock.yaml,
applies ``${VAR}`` substitution from the environment, resolves fault-profile inheritance
(``extends`` / ``schedule_from``), applies CLI overlays and computes a deterministic
``config_hash`` over the merged, canonical configuration.
"""

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict

from roc.domain.ids import canonical_json, sha256_hex

DEFAULT_CONFIG_DIR = Path("config")

_VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class ConfigError(Exception):
    """Raised for malformed or missing configuration."""


# --------------------------------------------------------------------------- harness.yaml


class BudgetsSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_llm_calls: int
    max_tool_calls: int
    max_wall_s: int


class RunSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    durability: str
    recursion_limit: int
    max_plan_attempts: int
    budgets: BudgetsSpec
    diagnosis_min_confidence: float


class RetryPolicySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_attempts: int
    base_delay_s: float
    max_delay_s: float
    deadline_s: float


class RetrySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    read: RetryPolicySpec
    write: RetryPolicySpec


class BreakerSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    failure_threshold: int
    cooldown_s: int
    required_tool_max_wait_s: int


class RepairSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    deterministic_fix: bool
    max_reasks: int
    secondary_model_last_resort: bool


class FallbackSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class HealingSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    retry: RetrySpec
    breaker: BreakerSpec
    repair: RepairSpec
    fallback: FallbackSpec


class ApprovalSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str
    auto_approver_id: str
    granularity: str


class EvidenceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_sweep: list[str]
    required_tools: list[str]
    max_probes: int
    follow_failed_upstream_logs: bool


class DefaultWaitSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_polls: int
    interval_s: int


class ChecksSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    default_wait: DefaultWaitSpec


class ContextSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    per_prompt_budget_tokens: dict[str, int]


class MemorySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collection: str
    top_k: int
    max_distance: float
    max_distance_hash: float
    eval_isolation: bool

    def distance_for(self, embeddings: str) -> float:
        """The recall cut-off for the embedding actually in use (§9.9.1).

        One threshold cannot serve both: the hashing embedding ranks the same documents in
        (almost) the same order, but its cosine distances are not on the same scale as a
        trained encoder's, so a single number would either drop every hash-mode hit or wave
        every ONNX-mode one through.
        """
        return self.max_distance_hash if embeddings == "hash" else self.max_distance


class ObservabilitySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project: str
    eval_project: str
    phoenix_endpoint: str
    jsonl_dir: str


class AuditSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    retention_days: int


class HarnessConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run: RunSpec
    healing: HealingSpec
    approval: ApprovalSpec
    evidence: EvidenceSpec
    checks: ChecksSpec
    context: ContextSpec
    memory: MemorySpec
    observability: ObservabilitySpec
    audit: AuditSpec


# --------------------------------------------------------------------------- faults.yaml


class FaultSchedEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str
    call_index: int
    fault: str
    variant: str | None = None


class FaultProfile(BaseModel):
    """Raw, per-profile fields as written in faults.yaml, before inheritance is resolved."""

    model_config = ConfigDict(extra="forbid")
    tool_fault_rate: float | None = None
    read_mix: dict[str, float] | None = None
    write_mix: dict[str, float] | None = None
    notify_mix: dict[str, float] | None = None
    llm_malformed_rate: float | None = None
    llm_outage_rate: float | None = None
    apply_scenario_overrides: bool | None = None
    schedule: list[FaultSchedEntry] | None = None
    extends: str | None = None
    schedule_from: str | None = None


class FaultsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profiles: dict[str, FaultProfile]


class ResolvedFaultProfile(BaseModel):
    """A fault profile after ``extends``/``schedule_from`` inheritance has been flattened."""

    model_config = ConfigDict(extra="forbid")
    name: str
    tool_fault_rate: float = 0.0
    read_mix: dict[str, float] = {}
    write_mix: dict[str, float] = {}
    notify_mix: dict[str, float] = {}
    llm_malformed_rate: float = 0.0
    llm_outage_rate: float = 0.0
    apply_scenario_overrides: bool = False
    schedule: list[FaultSchedEntry] = []


def resolve_fault_profile(
    faults: FaultsConfig, name: str, *, _seen: tuple[str, ...] = ()
) -> ResolvedFaultProfile:
    if name not in faults.profiles:
        raise ConfigError(f"unknown fault profile: {name}")
    if name in _seen:
        raise ConfigError(f"fault profile inheritance cycle: {_seen + (name,)}")
    raw = faults.profiles[name]

    if raw.extends:
        base = resolve_fault_profile(faults, raw.extends, _seen=_seen + (name,))
        merged: dict[str, Any] = base.model_dump()
    else:
        merged = ResolvedFaultProfile(name=name).model_dump()

    for field in (
        "tool_fault_rate",
        "read_mix",
        "write_mix",
        "notify_mix",
        "llm_malformed_rate",
        "llm_outage_rate",
        "apply_scenario_overrides",
    ):
        value = getattr(raw, field)
        if value is not None:
            merged[field] = value

    if raw.schedule_from:
        source = resolve_fault_profile(faults, raw.schedule_from, _seen=_seen + (name,))
        merged["schedule"] = [s.model_dump() for s in source.schedule]
    elif raw.schedule is not None:
        merged["schedule"] = [s.model_dump() for s in raw.schedule]

    merged["name"] = name
    return ResolvedFaultProfile.model_validate(merged)


# --------------------------------------------------------------------------- models.yaml


class RoleSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str
    api_key_env: str | None = None
    api_base: str | None = None


class RouterSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fallbacks: list[dict[str, list[str]]]
    num_retries: int
    allowed_fails: int
    cooldown_time: int


class HealingOffRouterSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fallbacks: list[dict[str, list[str]]]
    num_retries: int


class ModelParamsSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    temperature: float
    timeout_s: int
    max_tokens: int


class ModelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    roles: dict[str, RoleSpec]
    params: ModelParamsSpec
    router: RouterSpec
    healing_off_router: HealingOffRouterSpec
    json_mode: str


# --------------------------------------------------------------------------- prompts.lock.yaml


class PromptsLock(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sets: dict[str, dict[str, str]]
    active: str


# --------------------------------------------------------------------------- substitution + loading


def substitute_env(value: Any, env: Mapping[str, str]) -> Any:
    """Recursively replace ``${VAR}`` in strings with ``env[VAR]`` (empty string if unset)."""
    if isinstance(value, str):
        return _VAR_PATTERN.sub(lambda m: env.get(m.group(1), ""), value)
    if isinstance(value, dict):
        return {k: substitute_env(v, env) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_env(v, env) for v in value]
    return value


def _read_yaml(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ConfigError(f"{path} did not parse to a mapping")
    return data


def load_harness_config(path: Path = DEFAULT_CONFIG_DIR / "harness.yaml") -> HarnessConfig:
    return HarnessConfig.model_validate(_read_yaml(path))


def load_faults_config(path: Path = DEFAULT_CONFIG_DIR / "faults.yaml") -> FaultsConfig:
    return FaultsConfig.model_validate(_read_yaml(path))


def load_models_config(
    path: Path = DEFAULT_CONFIG_DIR / "models.yaml", env: Mapping[str, str] | None = None
) -> ModelsConfig:
    raw = _read_yaml(path)
    substituted = substitute_env(raw, env if env is not None else os.environ)
    return ModelsConfig.model_validate(substituted)


def load_prompts_lock(path: Path = DEFAULT_CONFIG_DIR / "prompts.lock.yaml") -> PromptsLock:
    return PromptsLock.model_validate(_read_yaml(path))


# --------------------------------------------------------------------------- merged config + hash


class MergedConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    harness: HarnessConfig
    fault_profile: ResolvedFaultProfile
    models: ModelsConfig
    prompts_set: str
    prompts: dict[str, str]
    config_hash: str


#: §9.13.5 #9's ablation mechanisms, and the existing (no new schema fields) knob each one
#: overlays to mean "disabled" once P8's retry/breaker/repair/fallback code reads it: a single
#: attempt (no retry), a threshold no run can reach (breaker never opens), zero re-asks and no
#: secondary-model escalation (no repair), and the fallback spec's own `enabled` flag.
DisableMechanism = Literal["retry", "breaker", "repair", "fallback"]

_NEVER_TRIPS_THRESHOLD = 1_000_000_000


def _disable_healing_mechanism(healing: HealingSpec, mechanism: DisableMechanism) -> HealingSpec:
    if mechanism == "retry":
        no_retry = healing.retry.model_copy(
            update={
                "read": healing.retry.read.model_copy(update={"max_attempts": 1}),
                "write": healing.retry.write.model_copy(update={"max_attempts": 1}),
            }
        )
        return healing.model_copy(update={"retry": no_retry})
    if mechanism == "breaker":
        no_breaker = healing.breaker.model_copy(
            update={"failure_threshold": _NEVER_TRIPS_THRESHOLD}
        )
        return healing.model_copy(update={"breaker": no_breaker})
    if mechanism == "repair":
        no_repair = healing.repair.model_copy(
            update={"max_reasks": 0, "secondary_model_last_resort": False}
        )
        return healing.model_copy(update={"repair": no_repair})
    no_fallback = healing.fallback.model_copy(update={"enabled": False})
    return healing.model_copy(update={"fallback": no_fallback})


def build_config(
    config_dir: Path = DEFAULT_CONFIG_DIR,
    *,
    faults: str = "none",
    healing: bool | None = None,
    disable_mechanism: DisableMechanism | None = None,
    prompts: str | None = None,
    env: Mapping[str, str] | None = None,
) -> MergedConfig:
    """Load all four config files, apply overlays, resolve inheritance and hash the result."""
    harness = load_harness_config(config_dir / "harness.yaml")
    faults_cfg = load_faults_config(config_dir / "faults.yaml")
    models = load_models_config(config_dir / "models.yaml", env=env)
    prompts_lock = load_prompts_lock(config_dir / "prompts.lock.yaml")

    if healing is not None:
        harness = harness.model_copy(
            update={"healing": harness.healing.model_copy(update={"enabled": healing})}
        )
    if disable_mechanism is not None:
        harness = harness.model_copy(
            update={"healing": _disable_healing_mechanism(harness.healing, disable_mechanism)}
        )

    resolved_profile = resolve_fault_profile(faults_cfg, faults)

    prompts_set = prompts or prompts_lock.active
    if prompts_set not in prompts_lock.sets:
        raise ConfigError(f"unknown prompt set: {prompts_set}")

    payload = {
        "harness": harness.model_dump(mode="json"),
        "fault_profile": resolved_profile.model_dump(mode="json"),
        "models": models.model_dump(mode="json"),
        "prompts_set": prompts_set,
        "prompts": prompts_lock.sets[prompts_set],
    }
    config_hash = sha256_hex(canonical_json(payload))

    return MergedConfig.model_validate({**payload, "config_hash": config_hash})
