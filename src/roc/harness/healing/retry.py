"""Tool-call retry with deterministic back-off (implementation.md §9.11.2).

I6: ``sleep=clock.sleep`` is the only sleeping tenacity does here — never the wall clock.
I7: the jitter is a pure function of the caller's ``key`` (built from run_key/tool/call_index),
not real randomness, so a retried run's back-off schedule is reproducible.
"""

from collections.abc import Callable
from datetime import datetime
from hashlib import sha256
from typing import Protocol

from tenacity import RetryCallState, Retrying, retry_if_exception_type, stop_after_attempt
from tenacity.stop import stop_base
from tenacity.wait import wait_base

from roc.config import RetryPolicySpec
from roc.harness.errors import ToolMalformedResponse, ToolRateLimited, ToolTimeout, ToolUnavailable

RETRYABLE: tuple[type[Exception], ...] = (
    ToolTimeout,
    ToolUnavailable,
    ToolRateLimited,
    ToolMalformedResponse,
)


class ClockProtocol(Protocol):
    def now(self) -> datetime: ...
    def sleep(self, seconds: float) -> datetime: ...


def jitter_u(key: str) -> float:
    """A deterministic draw in ``[0, 1)`` from ``key``.

    Its own hash namespace (``retry-jitter|``) keeps back-off jitter independent of
    ``roc.mockenv.faults``'s draw space, so retrying never perturbs later fault decisions.
    """
    digest = sha256(f"retry-jitter|{key}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


class SeededExponentialJitter(wait_base):
    """``min(cap, base * 2**(attempt-1))``, jittered by :func:`jitter_u`, honouring
    ``ToolRateLimited.retry_after_s`` as a floor when present."""

    def __init__(
        self, policy: RetryPolicySpec, key: str, *, honour_retry_after: bool = True
    ) -> None:
        self._policy = policy
        self._key = key
        self._honour_retry_after = honour_retry_after

    def __call__(self, retry_state: RetryCallState) -> float:
        n = retry_state.attempt_number
        base = min(self._policy.max_delay_s, self._policy.base_delay_s * (2 ** (n - 1)))
        wait: float = base * jitter_u(f"{self._key}:{n}")
        exc = retry_state.outcome.exception() if retry_state.outcome is not None else None
        retry_after: float | None = getattr(exc, "retry_after_s", None)
        if self._honour_retry_after and retry_after is not None:
            wait = max(wait, float(retry_after))
        return wait


class StopAfterSimDeadline(stop_base):
    """Stops once ``deadline_s`` of *simulated* time has elapsed since the call started —
    tenacity's own ``stop_after_delay`` uses the wall clock, which I6 forbids."""

    def __init__(self, clock: ClockProtocol, deadline_s: float, started_at: datetime) -> None:
        self._clock = clock
        self._deadline_s = deadline_s
        self._started_at = started_at

    def __call__(self, retry_state: RetryCallState) -> bool:
        elapsed = (self._clock.now() - self._started_at).total_seconds()
        return elapsed >= self._deadline_s


def build_retrying(
    policy: RetryPolicySpec,
    clock: ClockProtocol,
    *,
    key: str,
    before_sleep: Callable[[RetryCallState], None] | None = None,
) -> Retrying:
    """One :class:`tenacity.Retrying` for one logical call.

    ``policy.max_attempts`` attempts, exponential back-off capped at ``max_delay_s`` and
    jittered deterministically by ``key``, bounded additionally by ``deadline_s`` of simulated
    time; only :data:`RETRYABLE` exceptions are retried, everything else (including
    ``CircuitOpen``) reraises on the first attempt.
    """
    started_at = clock.now()

    def sim_sleep(seconds: int | float) -> None:
        clock.sleep(float(seconds))

    return Retrying(
        stop=stop_after_attempt(policy.max_attempts)
        | StopAfterSimDeadline(clock, policy.deadline_s, started_at),
        wait=SeededExponentialJitter(policy, key),
        retry=retry_if_exception_type(RETRYABLE),
        sleep=sim_sleep,
        before_sleep=before_sleep,
        reraise=True,
    )
