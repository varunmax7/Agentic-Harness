"""Simulated clock (implementation.md §P2.1).

Time in the mock ops world never advances by itself and never touches the wall clock
(invariant I6: no ``time.sleep`` anywhere in ``src/roc``). Every tool call, wait and
back-off advances the clock explicitly through this class. State is persisted in the
run's ``world.db`` so the clock survives crash-resume.
"""

import sqlite3
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), name="IST")


def parse_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def format_iso(dt: datetime) -> str:
    return dt.astimezone(IST).isoformat()


class SimClock:
    """A monotonic, persisted, IST-zoned clock over a single ``sim_clock`` row."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    @classmethod
    def init(cls, conn: sqlite3.Connection, start: datetime) -> "SimClock":
        """Set the starting time. Participates in the caller's transaction if one is open
        (autocommit otherwise) — it must never call ``commit()`` itself."""
        conn.execute(
            "INSERT INTO sim_clock (id, now) VALUES (1, ?) "
            "ON CONFLICT(id) DO UPDATE SET now = excluded.now",
            (format_iso(start),),
        )
        return cls(conn)

    def now(self) -> datetime:
        row = self._conn.execute("SELECT now FROM sim_clock WHERE id = 1").fetchone()
        if row is None:
            raise RuntimeError("sim_clock not initialized; call SimClock.init() first")
        return parse_iso(row[0])

    def advance(self, seconds: float) -> datetime:
        if seconds < 0:
            raise ValueError(f"cannot advance the sim clock by a negative amount: {seconds}")
        new_now = self.now() + timedelta(seconds=seconds)
        self._conn.execute("UPDATE sim_clock SET now = ? WHERE id = 1", (format_iso(new_now),))
        return new_now

    def sleep(self, seconds: float) -> datetime:
        """Alias for :meth:`advance` — the only acceptable "sleep" in ``src/roc`` (I6)."""
        return self.advance(seconds)
