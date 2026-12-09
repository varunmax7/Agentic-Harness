from datetime import UTC, datetime, timedelta

import pytest

from roc.config import RetryPolicySpec
from roc.harness.errors import ToolArgsInvalid, ToolRateLimited, ToolTimeout
from roc.harness.healing.retry import build_retrying, jitter_u


class FakeClock:
    """A `ClockProtocol` that advances on `sleep`, like `SimClock`, but with no DB."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def sleep(self, seconds: float) -> datetime:
        self._now += timedelta(seconds=seconds)
        return self._now


POLICY = RetryPolicySpec(max_attempts=4, base_delay_s=1.0, max_delay_s=8.0, deadline_s=60)


def test_jitter_u_is_deterministic_and_bounded() -> None:
    a = jitter_u("k:1")
    b = jitter_u("k:1")
    c = jitter_u("k:2")
    assert a == b
    assert a != c
    assert 0.0 <= a < 1.0


def test_retrying_succeeds_after_transient_failures() -> None:
    clock = FakeClock()
    calls = {"n": 0}

    def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise ToolTimeout("fetch_logs")
        return "ok"

    retrying = build_retrying(POLICY, clock, key="run:tool:fetch_logs")
    assert retrying(flaky) == "ok"
    assert calls["n"] == 3
    assert clock.now() > datetime(2026, 1, 1, tzinfo=UTC)  # back-off actually slept


def test_retrying_reraises_after_max_attempts() -> None:
    clock = FakeClock()

    def always_fails() -> str:
        raise ToolTimeout("fetch_logs")

    retrying = build_retrying(POLICY, clock, key="run:tool:fetch_logs")
    with pytest.raises(ToolTimeout):
        retrying(always_fails)


def test_non_retryable_exception_reraises_on_first_attempt() -> None:
    clock = FakeClock()
    calls = {"n": 0}

    def bad_args() -> str:
        calls["n"] += 1
        raise ToolArgsInvalid("tool", "bad")

    retrying = build_retrying(POLICY, clock, key="run:tool:x")
    with pytest.raises(ToolArgsInvalid):
        retrying(bad_args)
    assert calls["n"] == 1


def test_retry_after_is_honoured_as_a_floor_on_wait() -> None:
    clock = FakeClock()
    calls = {"n": 0}

    def rate_limited() -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise ToolRateLimited("tool", retry_after_s=30)
        return "ok"

    retrying = build_retrying(POLICY, clock, key="run:tool:y")
    before = clock.now()
    assert retrying(rate_limited) == "ok"
    assert (clock.now() - before).total_seconds() >= 30


def test_deadline_stops_retrying_within_simulated_time() -> None:
    clock = FakeClock()
    tight_policy = RetryPolicySpec(
        max_attempts=100, base_delay_s=100, max_delay_s=100, deadline_s=10
    )

    def always_fails() -> str:
        raise ToolTimeout("tool")

    retrying = build_retrying(tight_policy, clock, key="run:tool:z")
    with pytest.raises(ToolTimeout):
        retrying(always_fails)
    # one base_delay_s=100 sleep already blows the 10s deadline, so it stops fast.
    assert (clock.now() - datetime(2026, 1, 1, tzinfo=UTC)).total_seconds() < 300


def test_jitter_and_retry_after_are_a_pure_function_of_key_and_attempt() -> None:
    """I7: two identical runs produce identical back-off schedules."""
    clock_a, clock_b = FakeClock(), FakeClock()
    calls_a, calls_b = {"n": 0}, {"n": 0}

    def flaky(calls: dict[str, int]) -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise ToolTimeout("tool")
        return "ok"

    build_retrying(POLICY, clock_a, key="same-key")(lambda: flaky(calls_a))
    build_retrying(POLICY, clock_b, key="same-key")(lambda: flaky(calls_b))
    assert clock_a.now() == clock_b.now()
