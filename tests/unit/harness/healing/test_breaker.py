from datetime import UTC, datetime, timedelta

from roc.config import BreakerSpec
from roc.domain.enums import HealingEventType
from roc.harness.healing.breaker import CircuitBreaker


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)


CFG = BreakerSpec(failure_threshold=3, cooldown_s=60, required_tool_max_wait_s=300)


def make_breaker() -> tuple[CircuitBreaker, FakeClock, list[tuple[HealingEventType, str, str]]]:
    clock = FakeClock()
    events: list[tuple[HealingEventType, str, str]] = []
    breaker = CircuitBreaker(CFG, clock, lambda t, tool, detail: events.append((t, tool, detail)))
    return breaker, clock, events


def test_closed_by_default() -> None:
    breaker, _clock, _events = make_breaker()
    assert breaker.before_call("fetch_logs") == "closed"


def test_opens_after_failure_threshold_consecutive_failures() -> None:
    breaker, _clock, events = make_breaker()
    for _ in range(CFG.failure_threshold - 1):
        breaker.record_failure("fetch_logs")
        assert breaker.before_call("fetch_logs") == "closed"
    breaker.record_failure("fetch_logs")
    assert breaker.before_call("fetch_logs") == "blocked"
    assert events[-1][0] is HealingEventType.BREAKER_OPEN


def test_success_resets_the_failure_count() -> None:
    breaker, _clock, _events = make_breaker()
    breaker.record_failure("fetch_logs")
    breaker.record_failure("fetch_logs")
    breaker.record_success("fetch_logs")
    breaker.record_failure("fetch_logs")
    breaker.record_failure("fetch_logs")
    assert breaker.before_call("fetch_logs") == "closed"  # only 2 consecutive since the reset


def test_half_opens_after_cooldown_and_closes_on_probe_success() -> None:
    breaker, clock, events = make_breaker()
    for _ in range(CFG.failure_threshold):
        breaker.record_failure("fetch_logs")
    assert breaker.before_call("fetch_logs") == "blocked"

    clock.advance(CFG.cooldown_s - 1)
    assert breaker.before_call("fetch_logs") == "blocked"

    clock.advance(1)
    assert breaker.before_call("fetch_logs") == "probe"
    assert events[-1][0] is HealingEventType.BREAKER_HALF_OPEN

    breaker.record_success("fetch_logs")
    assert events[-1][0] is HealingEventType.BREAKER_CLOSE
    assert breaker.before_call("fetch_logs") == "closed"


def test_half_open_probe_failure_reopens_immediately() -> None:
    breaker, clock, events = make_breaker()
    for _ in range(CFG.failure_threshold):
        breaker.record_failure("fetch_logs")
    clock.advance(CFG.cooldown_s)
    assert breaker.before_call("fetch_logs") == "probe"

    breaker.record_failure("fetch_logs")
    assert events[-1][0] is HealingEventType.BREAKER_OPEN
    assert breaker.before_call("fetch_logs") == "blocked"


def test_breakers_are_independent_per_tool() -> None:
    breaker, _clock, _events = make_breaker()
    for _ in range(CFG.failure_threshold):
        breaker.record_failure("fetch_logs")
    assert breaker.before_call("fetch_logs") == "blocked"
    assert breaker.before_call("get_job_status") == "closed"
