"""Fault determinism and injection rate (§9.6, I7)."""

from roc.config import ResolvedFaultProfile
from roc.domain.enums import ToolKind
from roc.mockenv.faults import FaultInjector, ScenarioFaultOverrides

PROFILE = ResolvedFaultProfile(
    name="f30",
    tool_fault_rate=0.30,
    read_mix={
        "TIMEOUT": 0.35,
        "TRANSIENT_5XX": 0.25,
        "RATE_LIMIT_429": 0.10,
        "MALFORMED_PAYLOAD": 0.20,
        "TRUNCATED_PAYLOAD": 0.10,
    },
    write_mix={
        "WRITE_TIMEOUT_BEFORE_COMMIT": 0.40,
        "WRITE_TIMEOUT_AFTER_COMMIT": 0.30,
        "TRANSIENT_5XX": 0.30,
    },
    notify_mix={"TIMEOUT": 0.5, "TRANSIENT_5XX": 0.5},
    llm_malformed_rate=0.15,
    llm_outage_rate=0.10,
)


def test_decide_tool_is_a_pure_function_of_its_inputs() -> None:
    inj = FaultInjector(PROFILE, seed=42)
    a = inj.decide_tool(run_key="S01|r0", tool="fetch_logs", kind=ToolKind.READ, call_index=7)
    b = inj.decide_tool(run_key="S01|r0", tool="fetch_logs", kind=ToolKind.READ, call_index=7)
    assert a == b


def test_different_seed_or_run_key_changes_decisions() -> None:
    inj1 = FaultInjector(PROFILE, seed=42)
    inj2 = FaultInjector(PROFILE, seed=43)
    decisions1 = [
        inj1.decide_tool(run_key="S01|r0", tool="t", kind=ToolKind.READ, call_index=i)
        for i in range(50)
    ]
    decisions2 = [
        inj2.decide_tool(run_key="S01|r0", tool="t", kind=ToolKind.READ, call_index=i)
        for i in range(50)
    ]
    assert decisions1 != decisions2


def test_injection_rate_within_tolerance() -> None:
    inj = FaultInjector(PROFILE, seed=42)
    n = 10_000
    hits = sum(
        1
        for i in range(n)
        if inj.decide_tool(
            run_key="rate-test|r0", tool="fetch_logs", kind=ToolKind.READ, call_index=i
        ).fault
        is not None
    )
    rate = hits / n
    assert abs(rate - 0.30) <= 0.015


def test_scheduled_fault_overrides_the_random_draw() -> None:
    from roc.config import FaultSchedEntry

    profile = PROFILE.model_copy(
        update={
            "schedule": [
                FaultSchedEntry(
                    target="tool:fetch_logs", call_index=0, fault="TIMEOUT", variant=None
                )
            ]
        }
    )
    inj = FaultInjector(profile, seed=42)
    decision = inj.decide_tool(
        run_key="S01|r0", tool="fetch_logs", kind=ToolKind.READ, call_index=0
    )
    assert decision.fault.value == "TIMEOUT"


def test_sustained_outage_requires_apply_scenario_overrides() -> None:
    profile = PROFILE.model_copy(update={"apply_scenario_overrides": True})
    overrides = ScenarioFaultOverrides(
        sustained_outages=[{"target": "tool:query_metrics", "from_call": 0, "to_call": 5}]
    )
    inj = FaultInjector(profile, seed=42, scenario_overrides=overrides)
    for i in range(6):
        decision = inj.decide_tool(
            run_key="S18|r0", tool="query_metrics", kind=ToolKind.READ, call_index=i
        )
        assert decision.fault.value == "SUSTAINED_OUTAGE"

    inj_without_flag = FaultInjector(PROFILE, seed=42, scenario_overrides=overrides)
    decision = inj_without_flag.decide_tool(
        run_key="S18|r0", tool="query_metrics", kind=ToolKind.READ, call_index=0
    )
    assert decision.fault is None or decision.fault.value != "SUSTAINED_OUTAGE"


def test_llm_primary_outage_override() -> None:
    profile = PROFILE.model_copy(
        update={"apply_scenario_overrides": True, "llm_outage_rate": 0.0, "llm_malformed_rate": 0.0}
    )
    overrides = ScenarioFaultOverrides(llm_primary_outage=True)
    inj = FaultInjector(profile, seed=42, scenario_overrides=overrides)
    decision = inj.decide_llm(run_key="S19|r0", prompt_id="diagnose", call_index=0)
    assert decision.fault.value == "LLM_OUTAGE"
