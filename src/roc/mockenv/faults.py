"""The fault injector (§9.6). Pure function of ``(seed, run_key, target, call_index, profile)``
(invariant I7) — not wired into anything yet; P3+ will have the executor and LLM gateway call
:meth:`FaultInjector.decide_tool` / :meth:`FaultInjector.decide_llm` before each real call.
"""

import hashlib
from dataclasses import dataclass, field
from typing import Any

from roc.config import ResolvedFaultProfile
from roc.domain.enums import FaultType, ToolKind

LLM_MALFORMED_VARIANTS: list[str] = [
    "prose_wrapped",
    "code_fenced",
    "trailing_comma",
    "single_quotes",
    "truncated",
    "prose_wrapped_truncated",
    "missing_field",
    "bad_enum",
    "hallucinated_ref",
]
RATE_LIMIT_RETRY_AFTER_S: list[int] = [2, 5, 10]


def _u(seed: int, *parts: object) -> float:
    """A deterministic draw in ``[0, 1)`` from ``sha256(seed|parts)`` (§9.6.1)."""
    h = hashlib.sha256("|".join(map(str, (seed, *parts))).encode()).digest()
    return int.from_bytes(h[:8], "big") / 2**64


def pick(mix: dict[str, float], u: float) -> str:
    """Weighted choice over ``mix`` (need not sum to exactly 1) using one draw ``u``."""
    total = sum(mix.values())
    if total <= 0:
        raise ValueError("empty or zero-weight fault mix")
    cum = 0.0
    for key, weight in mix.items():
        cum += weight / total
        if u < cum:
            return key
    return next(reversed(list(mix)))


def mix_for(profile: ResolvedFaultProfile, kind: ToolKind) -> dict[str, float]:
    return {
        ToolKind.READ: profile.read_mix,
        ToolKind.WRITE: profile.write_mix,
        ToolKind.NOTIFY: profile.notify_mix,
    }[kind]


@dataclass(frozen=True)
class FaultDecision:
    fault: FaultType | None
    variant: str | None = None
    retry_after_s: int | None = None


NO_FAULT = FaultDecision(fault=None)


@dataclass
class ScenarioFaultOverrides:
    sustained_outages: list[dict[str, Any]] = field(default_factory=list)
    llm_primary_outage: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ScenarioFaultOverrides":
        data = data or {}
        return cls(
            sustained_outages=list(data.get("sustained_outages", [])),
            llm_primary_outage=bool(data.get("llm_primary_outage", False)),
        )


class FaultInjector:
    """Deterministic fault decisions for one run (``run_key = f"{scenario_id}|r{repeat}"``)."""

    def __init__(
        self,
        profile: ResolvedFaultProfile,
        seed: int,
        *,
        scenario_overrides: ScenarioFaultOverrides | None = None,
    ) -> None:
        self.profile = profile
        self.seed = seed
        self.scenario_overrides = (
            scenario_overrides if scenario_overrides is not None else ScenarioFaultOverrides()
        )

    def _scheduled(self, target: str, call_index: int) -> FaultDecision | None:
        for entry in self.profile.schedule:
            if entry.target == target and entry.call_index == call_index:
                return FaultDecision(fault=FaultType(entry.fault), variant=entry.variant)
        return None

    def _in_sustained_outage(self, target: str, call_index: int) -> bool:
        if not self.profile.apply_scenario_overrides:
            return False
        for window in self.scenario_overrides.sustained_outages:
            if (
                window["target"] == target
                and window["from_call"] <= call_index <= window["to_call"]
            ):
                return True
        return False

    def decide_tool(
        self, *, run_key: str, tool: str, kind: ToolKind, call_index: int
    ) -> FaultDecision:
        target = f"tool:{tool}"
        if scheduled := self._scheduled(target, call_index):
            return scheduled
        if self._in_sustained_outage(target, call_index):
            return FaultDecision(fault=FaultType.SUSTAINED_OUTAGE)
        if (
            _u(self.seed, run_key, "tool", tool, call_index, "inject")
            >= self.profile.tool_fault_rate
        ):
            return NO_FAULT
        fault_name = pick(
            mix_for(self.profile, kind), _u(self.seed, run_key, "tool", tool, call_index, "type")
        )
        fault = FaultType(fault_name)
        if fault is FaultType.RATE_LIMIT_429:
            retry_after = pick(
                {str(v): 1.0 for v in RATE_LIMIT_RETRY_AFTER_S},
                _u(self.seed, run_key, "tool", tool, call_index, "retry_after"),
            )
            return FaultDecision(fault=fault, retry_after_s=int(retry_after))
        return FaultDecision(fault=fault)

    def decide_llm(self, *, run_key: str, prompt_id: str, call_index: int) -> FaultDecision:
        target = f"llm:{prompt_id}"
        if self.profile.apply_scenario_overrides and self.scenario_overrides.llm_primary_outage:
            return FaultDecision(fault=FaultType.LLM_OUTAGE)
        if scheduled := self._scheduled(target, call_index):
            return scheduled
        if (
            _u(self.seed, run_key, "llm", prompt_id, call_index, "outage")
            < self.profile.llm_outage_rate
        ):
            return FaultDecision(fault=FaultType.LLM_OUTAGE)
        if (
            _u(self.seed, run_key, "llm", prompt_id, call_index, "malformed")
            < self.profile.llm_malformed_rate
        ):
            variant = pick(
                {v: 1.0 for v in LLM_MALFORMED_VARIANTS},
                _u(self.seed, run_key, "llm", prompt_id, call_index, "variant"),
            )
            return FaultDecision(fault=FaultType.LLM_MALFORMED, variant=variant)
        return NO_FAULT
