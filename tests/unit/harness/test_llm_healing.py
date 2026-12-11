"""P8: fault injection + the output-repair pipeline, wired through `LLMGateway`."""

from typing import Any

import pytest

from roc.config import (
    BreakerSpec,
    FallbackSpec,
    HealingSpec,
    RepairSpec,
    RetryPolicySpec,
    RetrySpec,
)
from roc.domain.diagnosis import Diagnosis
from roc.domain.enums import FaultType
from roc.harness.llm import LLMError, LLMGateway, RepairExhausted
from roc.mockenv.faults import FaultDecision

DIAGNOSE_VARS = {
    "alert": {"job_id": "x", "business_date": "2026-12-02"},
    "evidence_digest": "x",
    "memory_hints": "x",
    "job_sheet": "x",
    "taxonomy": "x",
    "feedback": "x",
}

GOOD_DIAGNOSIS = {
    "root_cause": "DISK_FULL",
    "summary": "s",
    "evidence_refs": ["E1"],
    "affected": {"job_id": "x"},
    "confidence": 0.8,
    "alternatives": [],
}

HEALING_ON = HealingSpec(
    enabled=True,
    retry=RetrySpec(
        read=RetryPolicySpec(max_attempts=3, base_delay_s=0.1, max_delay_s=1, deadline_s=30),
        write=RetryPolicySpec(max_attempts=3, base_delay_s=0.1, max_delay_s=1, deadline_s=30),
    ),
    breaker=BreakerSpec(failure_threshold=5, cooldown_s=60, required_tool_max_wait_s=120),
    repair=RepairSpec(deterministic_fix=True, max_reasks=2, secondary_model_last_resort=True),
    fallback=FallbackSpec(enabled=True),
)


class ScriptedLLMFaultInjector:
    def __init__(self, decisions: list[FaultDecision]) -> None:
        self._decisions = decisions
        self._index = 0

    def decide_llm(self, *, run_key: str, prompt_id: str, call_index: int) -> FaultDecision:
        del run_key, prompt_id, call_index
        decision = self._decisions[min(self._index, len(self._decisions) - 1)]
        self._index += 1
        return decision


def test_llm_malformed_fault_is_recovered_by_reask_in_oracle_mode() -> None:
    gw = LLMGateway(
        llm_mode="oracle",
        healing=True,
        healing_cfg=HEALING_ON,
        fault_injector=ScriptedLLMFaultInjector(
            [FaultDecision(fault=FaultType.LLM_MALFORMED, variant="prose_wrapped_truncated")]
        ),
        run_key="S01|r0",
    )
    result = gw.structured("diagnose", "v1", DIAGNOSE_VARS, Diagnosis, oracle_json=GOOD_DIAGNOSIS)
    assert result.data.root_cause.value == "DISK_FULL"
    assert result.attempts >= 2  # the first attempt was corrupted; a re-ask recovered it


def test_llm_malformed_fault_with_healing_off_raises_llm_error() -> None:
    gw = LLMGateway(
        llm_mode="oracle",
        healing=False,
        fault_injector=ScriptedLLMFaultInjector(
            [FaultDecision(fault=FaultType.LLM_MALFORMED, variant="truncated")]
        ),
        run_key="S01|r0",
    )
    with pytest.raises(LLMError):
        gw.structured("diagnose", "v1", DIAGNOSE_VARS, Diagnosis, oracle_json=GOOD_DIAGNOSIS)


def test_repair_exhausted_when_every_reask_and_secondary_fail() -> None:
    gw = LLMGateway(
        llm_mode="mock",
        healing=True,
        healing_cfg=HEALING_ON,
        mock_responses={"diagnose": ["not json at all"] * 10},
    )
    with pytest.raises(RepairExhausted):
        gw.structured("diagnose", "v1", DIAGNOSE_VARS, Diagnosis)


def test_semantic_validator_rejects_a_hallucinated_reference() -> None:
    def refs_must_be_known(parsed: dict[str, Any]) -> list[str]:
        refs = parsed.get("evidence_refs", [])
        unknown = [r for r in refs if r != "E1"]
        return [f"unknown refs: {unknown}"] if unknown else []

    bad_then_good = [
        '{"root_cause": "DISK_FULL", "summary": "s", "evidence_refs": ["E99"], '
        '"affected": {"job_id": "x"}, "confidence": 0.8, "alternatives": []}',
        (
            '{"root_cause": "DISK_FULL", "summary": "s", "evidence_refs": ["E1"], '
            '"affected": {"job_id": "x"}, "confidence": 0.8, "alternatives": []}'
        ),
    ]
    gw = LLMGateway(
        llm_mode="mock",
        healing=True,
        healing_cfg=HEALING_ON,
        mock_responses={"diagnose": bad_then_good},
    )
    result = gw.structured(
        "diagnose", "v1", DIAGNOSE_VARS, Diagnosis, semantic_validators=[refs_must_be_known]
    )
    assert result.data.evidence_refs == ["E1"]


def test_llm_outage_falls_back_to_secondary_when_healing_on() -> None:
    gw = LLMGateway(
        llm_mode="oracle",
        healing=True,
        healing_cfg=HEALING_ON,
        fault_injector=ScriptedLLMFaultInjector([FaultDecision(fault=FaultType.LLM_OUTAGE)]),
        run_key="S01|r0",
    )
    result = gw.structured("diagnose", "v1", DIAGNOSE_VARS, Diagnosis, oracle_json=GOOD_DIAGNOSIS)
    assert result.data.root_cause.value == "DISK_FULL"
    assert result.model_served != "primary"


def test_llm_outage_raises_when_healing_off() -> None:
    gw = LLMGateway(
        llm_mode="oracle",
        healing=False,
        fault_injector=ScriptedLLMFaultInjector([FaultDecision(fault=FaultType.LLM_OUTAGE)]),
        run_key="S01|r0",
    )
    # no fallback configured (healing off) -> litellm itself raises for the forced outage,
    # which the gateway wraps into a HarnessError so routing's "any error -> fail" can see it.
    with pytest.raises(LLMError):
        gw.structured("diagnose", "v1", DIAGNOSE_VARS, Diagnosis, oracle_json=GOOD_DIAGNOSIS)


# ---- §9.12.2: healing shows up on the `llm.call` span, not just in the drained events ----


def _llm_call_span(tmp_path: Any) -> dict[str, Any]:
    """The one `llm.call` span of a gateway-only test.

    `unknown.jsonl`, because the file a span is written to comes from the `roc.run_id` that
    `run_span` stamps (§9.12.1) and these tests drive the gateway directly, with no run.
    """
    import json

    from roc.harness import telemetry

    telemetry.flush()
    lines = (tmp_path / "traces" / "unknown.jsonl").read_text().splitlines()
    spans = [json.loads(line) for line in lines if line.strip()]
    return next(s for s in spans if s["name"] == "llm.call")


def _trace_to(tmp_path: Any) -> None:
    from roc.harness import telemetry
    from roc.settings import RocSettings

    telemetry.init_tracing(RocSettings(var_dir=tmp_path, tracing="jsonl"))


def test_a_repaired_call_records_its_reasks_on_the_llm_call_span(tmp_path: Any) -> None:
    """§9.12.5's screenshot #2 points at a `REPAIR_REASK` event inside `diagnose`'s
    `llm.call`, and `roc.repair.steps` counts the ladder's extra attempts."""
    _trace_to(tmp_path)
    gw = LLMGateway(
        llm_mode="oracle",
        healing=True,
        healing_cfg=HEALING_ON,
        fault_injector=ScriptedLLMFaultInjector(
            [FaultDecision(fault=FaultType.LLM_MALFORMED, variant="prose_wrapped_truncated")]
        ),
        run_key="S01|r0",
    )
    result = gw.structured("diagnose", "v1", DIAGNOSE_VARS, Diagnosis, oracle_json=GOOD_DIAGNOSIS)

    span = _llm_call_span(tmp_path)
    assert span["attributes"]["roc.repair.steps"] == result.attempts - 1 >= 1
    assert span["attributes"]["roc.fallback"] is False
    assert "REPAIR_REASK" in {ev["name"] for ev in span["events"]}


def test_a_fallen_back_call_is_marked_on_the_llm_call_span(tmp_path: Any) -> None:
    """§9.12.5's screenshot #3: requested primary, served something else."""
    _trace_to(tmp_path)
    gw = LLMGateway(
        llm_mode="oracle",
        healing=True,
        healing_cfg=HEALING_ON,
        fault_injector=ScriptedLLMFaultInjector([FaultDecision(fault=FaultType.LLM_OUTAGE)]),
        run_key="S01|r0",
    )
    result = gw.structured("diagnose", "v1", DIAGNOSE_VARS, Diagnosis, oracle_json=GOOD_DIAGNOSIS)

    span = _llm_call_span(tmp_path)
    assert span["attributes"]["roc.fallback"] is True
    assert span["attributes"]["roc.model.requested"] == "primary"
    assert span["attributes"]["roc.model.served"] == result.model_served != "primary"
    assert "FALLBACK" in {ev["name"] for ev in span["events"]}
