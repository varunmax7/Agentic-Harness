"""Hash-chained audit log (implementation.md §9.12.3).

Every row's hash binds it to the previous row (`prev_hash`), so any edit or deletion
breaks the chain from that point on — `verify()` walks the chain and reports the first
broken `seq`.

Each row also records the `trace_id`/`span_id` of the span it was emitted inside (I11), so
the audit log and the trace cross-reference in both directions: a span carries its event's
`roc.event_id` (§9.12.2) and the event carries its span's ids.
"""

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

from roc.domain.ids import canonical_json, new_event_id, sha256_hex
from roc.harness import telemetry
from roc.harness.db import begin_immediate
from roc.harness.errors import AuditTampered

GENESIS_HASH = "0" * 64
_IST = ZoneInfo("Asia/Kolkata")

# implementation.md §9.12.3: event types marked `*` carry traceable=1.
TRACEABLE_EVENT_TYPES = frozenset(
    {
        "tool_called",
        "llm_called",
        "approval_requested",
        "approval_decision",
        "write_blocked_unapproved",
        "action_succeeded",
        "action_failed",
        "verification_completed",
        "escalated",
        "report_written",
    }
)

_ROW_COLUMNS = (
    "event_id",
    "ts_utc",
    "ts_ist",
    "sim_ts",
    "run_id",
    "thread_id",
    "incident_id",
    "actor",
    "event_type",
    "traceable",
    "payload_json",
    "trace_id",
    "span_id",
    "prev_hash",
)


class AuditCtx(Protocol):
    """The subset of a run context an audit event needs. RunCtx satisfies this structurally.

    Declared as read-only properties (not plain attributes) so a frozen dataclass like
    RunCtx — whose attributes are read-only — satisfies this Protocol under mypy.
    """

    @property
    def run_id(self) -> str | None: ...
    @property
    def thread_id(self) -> str | None: ...
    @property
    def incident_id(self) -> str | None: ...
    @property
    def trace_id(self) -> str | None: ...
    @property
    def span_id(self) -> str | None: ...
    @property
    def sim_ts(self) -> str | None: ...


@dataclass(frozen=True)
class NullAuditCtx:
    """A context with every field unset, for events with no run/thread yet."""

    run_id: str | None = None
    thread_id: str | None = None
    incident_id: str | None = None
    trace_id: str | None = None
    span_id: str | None = None
    sim_ts: str | None = None


def emit(
    conn: sqlite3.Connection,
    event_type: str,
    payload: dict[str, object],
    actor: str,
    ctx: AuditCtx,
    event_id: str | None = None,
) -> str:
    """Append one audit event under the hash chain. Returns the event's event_id.

    For side-effect events, pass a deterministic `event_id` (e.g. "approval_requested:APR-1") —
    INSERT OR IGNORE then makes re-emission after a crash a no-op rather than a duplicate.
    """
    eid = event_id or new_event_id(event_type)
    now = datetime.now(UTC)
    traceable = 1 if event_type in TRACEABLE_EVENT_TYPES else 0
    # I11: the row carries the ids of the span it was emitted inside. The ctx wins if it
    # names them explicitly; otherwise they come from the current span, because that is what
    # "inside" means and no call site has to remember to thread them through (§9.12.2 puts
    # every traceable event inside its own span, so there is always one to read).
    trace_id, span_id = ctx.trace_id, ctx.span_id
    if trace_id is None and span_id is None:
        trace_id, span_id = telemetry.current_ids()
    with begin_immediate(conn):
        prev_row = conn.execute(
            "SELECT hash FROM audit_events ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        prev_hash = prev_row["hash"] if prev_row is not None else GENESIS_HASH
        body = {
            "event_id": eid,
            "ts_utc": now.isoformat(),
            "ts_ist": now.astimezone(_IST).isoformat(),
            "sim_ts": ctx.sim_ts,
            "run_id": ctx.run_id,
            "thread_id": ctx.thread_id,
            "incident_id": ctx.incident_id,
            "actor": actor,
            "event_type": event_type,
            "traceable": traceable,
            "payload_json": canonical_json(payload),
            "trace_id": trace_id,
            "span_id": span_id,
            "prev_hash": prev_hash,
        }
        row_hash = sha256_hex(prev_hash + canonical_json(body))
        conn.execute(
            "INSERT OR IGNORE INTO audit_events "
            "(event_id, ts_utc, ts_ist, sim_ts, run_id, thread_id, incident_id, actor, "
            "event_type, traceable, payload_json, trace_id, span_id, prev_hash, hash) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (*(body[col] for col in _ROW_COLUMNS), row_hash),
        )
    return eid


def verify(conn: sqlite3.Connection) -> int:
    """Walk the chain in seq order. Returns the row count on success, raises AuditTampered."""
    rows = conn.execute(
        "SELECT seq, event_id, ts_utc, ts_ist, sim_ts, run_id, thread_id, incident_id, actor, "
        "event_type, traceable, payload_json, trace_id, span_id, prev_hash, hash "
        "FROM audit_events ORDER BY seq ASC"
    ).fetchall()
    prev_hash = GENESIS_HASH
    for row in rows:
        if row["prev_hash"] != prev_hash:
            raise AuditTampered(row["seq"])
        body = {col: row[col] for col in _ROW_COLUMNS}
        expected = sha256_hex(prev_hash + canonical_json(body))
        if expected != row["hash"]:
            raise AuditTampered(row["seq"])
        prev_hash = row["hash"]
    return len(rows)


def tail(
    conn: sqlite3.Connection, thread_id: str | None = None, limit: int = 50
) -> list[sqlite3.Row]:
    """The most recent audit events, oldest first, optionally filtered by thread_id."""
    if thread_id is None:
        rows = conn.execute(
            "SELECT * FROM audit_events ORDER BY seq DESC LIMIT ?", (limit,)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM audit_events WHERE thread_id = ? ORDER BY seq DESC LIMIT ?",
            (thread_id, limit),
        ).fetchall()
    return list(reversed(rows))


def _iter_since(conn: sqlite3.Connection, since: int) -> Iterator[sqlite3.Row]:
    yield from conn.execute("SELECT * FROM audit_events WHERE seq > ? ORDER BY seq ASC", (since,))


def export(conn: sqlite3.Connection, out: Path, since: int = 0) -> int:
    """Write events with seq > `since` to `out` as JSONL (one event object per line)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with out.open("w", encoding="utf-8") as fh:
        for row in _iter_since(conn, since):
            fh.write(canonical_json(dict(row)) + "\n")
            count += 1
    return count
