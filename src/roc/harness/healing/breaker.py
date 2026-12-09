"""Per-(run, tool) circuit breaker, on sim time (implementation.md §9.11.3).

One instance lives on the `ToolExecutor` for the life of a run, so state persists across the
many logical calls a single run makes to the same tool. `CLOSED -> (>= failure_threshold
consecutive failed attempts) -> OPEN -> (cooldown_s sim-seconds later) -> HALF_OPEN (one probe)
-> success CLOSED / failure OPEN`.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal, Protocol

from roc.config import BreakerSpec
from roc.domain.enums import HealingEventType


class ClockProtocol(Protocol):
    def now(self) -> datetime: ...


class BreakerState(StrEnum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


Gate = Literal["closed", "probe", "blocked"]


@dataclass
class _ToolBreaker:
    state: BreakerState = BreakerState.CLOSED
    consecutive_failures: int = 0
    opened_at: datetime | None = None


class OnTransition(Protocol):
    def __call__(self, event_type: HealingEventType, tool: str, detail: str) -> None: ...


class CircuitBreaker:
    def __init__(self, cfg: BreakerSpec, clock: ClockProtocol, on_transition: OnTransition) -> None:
        self._cfg = cfg
        self._clock = clock
        self._on_transition = on_transition
        self._tools: dict[str, _ToolBreaker] = {}

    def _get(self, tool: str) -> _ToolBreaker:
        return self._tools.setdefault(tool, _ToolBreaker())

    def before_call(self, tool: str) -> Gate:
        """Call once per attempt, before any fault draw: OPEN calls fail fast and consume no
        draw (§9.6.3's "do not consume a fault draw")."""
        state = self._get(tool)
        if state.state is BreakerState.CLOSED:
            return "closed"
        if state.state is BreakerState.HALF_OPEN:
            return "probe"
        assert state.opened_at is not None
        elapsed = (self._clock.now() - state.opened_at).total_seconds()
        if elapsed >= self._cfg.cooldown_s:
            state.state = BreakerState.HALF_OPEN
            self._on_transition(
                HealingEventType.BREAKER_HALF_OPEN,
                tool,
                f"cooldown of {self._cfg.cooldown_s}s elapsed; probing",
            )
            return "probe"
        return "blocked"

    def record_success(self, tool: str) -> None:
        state = self._get(tool)
        was_open = state.state is not BreakerState.CLOSED
        state.state = BreakerState.CLOSED
        state.consecutive_failures = 0
        state.opened_at = None
        if was_open:
            self._on_transition(HealingEventType.BREAKER_CLOSE, tool, "half-open probe succeeded")

    def record_failure(self, tool: str) -> None:
        state = self._get(tool)
        if state.state is BreakerState.HALF_OPEN:
            state.state = BreakerState.OPEN
            state.opened_at = self._clock.now()
            self._on_transition(HealingEventType.BREAKER_OPEN, tool, "half-open probe failed")
            return
        state.consecutive_failures += 1
        if state.consecutive_failures >= self._cfg.failure_threshold:
            state.state = BreakerState.OPEN
            state.opened_at = self._clock.now()
            self._on_transition(
                HealingEventType.BREAKER_OPEN,
                tool,
                f"{state.consecutive_failures} consecutive failed attempts",
            )
