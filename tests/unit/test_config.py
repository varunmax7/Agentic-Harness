from pathlib import Path

import pytest

from roc.config import (
    ConfigError,
    build_config,
    load_faults_config,
    resolve_fault_profile,
    substitute_env,
)

CONFIG_DIR = Path("config")

ENV = {
    "ROC_PRIMARY_MODEL": "gemini/gemini-2.0-flash",
    "ROC_PRIMARY_KEY_ENV": "GEMINI_API_KEY",
    "ROC_SECONDARY_MODEL": "anthropic/claude-haiku",
    "ROC_SECONDARY_KEY_ENV": "ANTHROPIC_API_KEY",
}


def test_substitute_env_replaces_var_and_leaves_unknown_blank() -> None:
    out = substitute_env({"a": "${FOO}", "b": [1, "${BAR}"]}, {"FOO": "hello"})
    assert out == {"a": "hello", "b": [1, ""]}


def test_resolve_fault_profile_none_is_all_zero() -> None:
    faults = load_faults_config(CONFIG_DIR / "faults.yaml")
    profile = resolve_fault_profile(faults, "none")
    assert profile.tool_fault_rate == 0.0
    assert profile.schedule == []


def test_resolve_fault_profile_f30_rates() -> None:
    faults = load_faults_config(CONFIG_DIR / "faults.yaml")
    profile = resolve_fault_profile(faults, "f30")
    assert profile.tool_fault_rate == pytest.approx(0.30)
    assert profile.apply_scenario_overrides is True
    assert profile.read_mix["TIMEOUT"] == pytest.approx(0.35)


def test_resolve_fault_profile_demo_f30_inherits_rate_and_schedule() -> None:
    faults = load_faults_config(CONFIG_DIR / "faults.yaml")
    f30 = resolve_fault_profile(faults, "f30")
    worked = resolve_fault_profile(faults, "worked-example")
    demo = resolve_fault_profile(faults, "demo-f30")
    assert demo.tool_fault_rate == f30.tool_fault_rate
    assert [s.model_dump() for s in demo.schedule] == [s.model_dump() for s in worked.schedule]
    assert demo.schedule != []


def test_resolve_fault_profile_unknown_raises() -> None:
    faults = load_faults_config(CONFIG_DIR / "faults.yaml")
    with pytest.raises(ConfigError):
        resolve_fault_profile(faults, "does-not-exist")


def test_build_config_overlay_precedence_healing() -> None:
    off = build_config(CONFIG_DIR, faults="none", healing=False, env=ENV)
    on = build_config(CONFIG_DIR, faults="none", healing=True, env=ENV)
    assert off.harness.healing.enabled is False
    assert on.harness.healing.enabled is True
    assert off.config_hash != on.config_hash


def test_build_config_overlay_precedence_prompts() -> None:
    v1 = build_config(CONFIG_DIR, faults="none", prompts="v1", env=ENV)
    v2 = build_config(CONFIG_DIR, faults="none", prompts="v2", env=ENV)
    assert v1.prompts_set == "v1"
    assert v2.prompts_set == "v2"
    assert v1.prompts["diagnose"] == "v1"
    assert v2.prompts["diagnose"] == "v2"
    assert v1.config_hash != v2.config_hash


def test_build_config_default_prompt_set_comes_from_lock_file() -> None:
    cfg = build_config(CONFIG_DIR, faults="none", env=ENV)
    assert cfg.prompts_set == "v1"  # config/prompts.lock.yaml: active: v1


def test_build_config_is_deterministic_for_same_inputs() -> None:
    cfg1 = build_config(CONFIG_DIR, faults="f30", healing=False, env=ENV)
    cfg2 = build_config(CONFIG_DIR, faults="f30", healing=False, env=ENV)
    assert cfg1.config_hash == cfg2.config_hash


def test_build_config_unknown_prompt_set_raises() -> None:
    with pytest.raises(ConfigError):
        build_config(CONFIG_DIR, faults="none", prompts="v99", env=ENV)


def test_disable_mechanism_retry_caps_both_attempt_counts_at_one() -> None:
    baseline = build_config(CONFIG_DIR, faults="f30", healing=True, env=ENV)
    cfg = build_config(CONFIG_DIR, faults="f30", healing=True, disable_mechanism="retry", env=ENV)
    assert cfg.harness.healing.enabled is True  # ablation disables one mechanism, not healing
    assert cfg.harness.healing.retry.read.max_attempts == 1
    assert cfg.harness.healing.retry.write.max_attempts == 1
    assert cfg.harness.healing.breaker == baseline.harness.healing.breaker
    assert cfg.config_hash != baseline.config_hash


def test_disable_mechanism_breaker_sets_an_unreachable_threshold() -> None:
    cfg = build_config(CONFIG_DIR, faults="f30", healing=True, disable_mechanism="breaker", env=ENV)
    assert cfg.harness.healing.breaker.failure_threshold >= 1_000_000_000


def test_disable_mechanism_repair_zeroes_reasks_and_drops_secondary_model() -> None:
    cfg = build_config(CONFIG_DIR, faults="f30", healing=True, disable_mechanism="repair", env=ENV)
    assert cfg.harness.healing.repair.max_reasks == 0
    assert cfg.harness.healing.repair.secondary_model_last_resort is False


def test_disable_mechanism_fallback_turns_off_the_fallback_flag() -> None:
    cfg = build_config(
        CONFIG_DIR, faults="f30", healing=True, disable_mechanism="fallback", env=ENV
    )
    assert cfg.harness.healing.fallback.enabled is False


def test_disable_mechanism_is_deterministic_and_order_independent_of_healing_overlay() -> None:
    cfg1 = build_config(CONFIG_DIR, faults="f30", healing=True, disable_mechanism="retry", env=ENV)
    cfg2 = build_config(CONFIG_DIR, faults="f30", healing=True, disable_mechanism="retry", env=ENV)
    assert cfg1.config_hash == cfg2.config_hash
