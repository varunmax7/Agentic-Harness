import sqlite3
from datetime import datetime

from roc.mockenv.clock import IST, SimClock


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.executescript(
        "CREATE TABLE sim_clock (id INTEGER PRIMARY KEY CHECK (id = 1), now TEXT NOT NULL);"
    )
    return conn


def test_init_and_now() -> None:
    clock = SimClock.init(_conn(), datetime(2026, 12, 3, 2, 0, 0, tzinfo=IST))
    assert clock.now() == datetime(2026, 12, 3, 2, 0, 0, tzinfo=IST)


def test_advance_is_monotonic_and_never_negative() -> None:
    clock = SimClock.init(_conn(), datetime(2026, 12, 3, 2, 0, 0, tzinfo=IST))
    after = clock.advance(90)
    assert after == datetime(2026, 12, 3, 2, 1, 30, tzinfo=IST)
    assert clock.now() == after


def test_sleep_is_an_alias_for_advance() -> None:
    clock = SimClock.init(_conn(), datetime(2026, 12, 3, 2, 0, 0, tzinfo=IST))
    assert clock.sleep(60) == clock.now()


def test_advance_rejects_negative_seconds() -> None:
    clock = SimClock.init(_conn(), datetime(2026, 12, 3, 2, 0, 0, tzinfo=IST))
    try:
        clock.advance(-1)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")


def test_persisted_across_reopen() -> None:
    conn = _conn()
    clock = SimClock.init(conn, datetime(2026, 12, 3, 2, 0, 0, tzinfo=IST))
    clock.advance(3600)
    reopened = SimClock(conn)
    assert reopened.now() == datetime(2026, 12, 3, 3, 0, 0, tzinfo=IST)
