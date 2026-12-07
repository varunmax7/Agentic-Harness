"""Trace completeness (§9.12.4, I11).

A run is **fully traced** iff the root `incident.run` span of its final runner invocation
exists and has ended (a crashed invocation's root never ends, so only the final one needs
to), and every `traceable=1` audit event for that run has a matching span in
`traces/<run_id>.jsonl` carrying the same `roc.event_id` attribute. `trace_completeness` is
the fraction of runs that are fully traced; the eval gate requires 1.0.
"""

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from roc.settings import get_settings

ROOT_SPAN_NAME = "incident.run"


@dataclass(frozen=True)
class TraceCheck:
    run_id: str
    root_span_ended: bool
    traceable_events: int
    missing_event_ids: tuple[str, ...] = field(default_factory=tuple)

    @property
    def fully_traced(self) -> bool:
        return self.root_span_ended and not self.missing_event_ids


def default_traces_dir() -> Path:
    return get_settings().var_dir / "traces"


def _read_spans(traces_dir: Path, run_id: str) -> list[dict[str, Any]]:
    path = traces_dir / f"{run_id}.jsonl"
    if not path.exists():
        return []
    spans: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            spans.append(json.loads(line))
    return spans


def _traceable_event_ids(conn: sqlite3.Connection, run_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT event_id FROM audit_events WHERE run_id = ? AND traceable = 1", (run_id,)
    ).fetchall()
    return [str(row["event_id"]) for row in rows]


def check_run(
    conn: sqlite3.Connection, run_id: str, *, traces_dir: Path | None = None
) -> TraceCheck:
    spans = _read_spans(traces_dir or default_traces_dir(), run_id)
    root_ended = any(
        sp.get("name") == ROOT_SPAN_NAME and sp.get("end_time") is not None for sp in spans
    )
    span_event_ids = {
        sp["attributes"]["roc.event_id"]
        for sp in spans
        if "roc.event_id" in (sp.get("attributes") or {})
    }
    required = _traceable_event_ids(conn, run_id)
    missing = tuple(eid for eid in required if eid not in span_event_ids)
    return TraceCheck(
        run_id=run_id,
        root_span_ended=root_ended,
        traceable_events=len(required),
        missing_event_ids=missing,
    )


def trace_completeness(
    conn: sqlite3.Connection, run_ids: Sequence[str], *, traces_dir: Path | None = None
) -> float:
    """Fraction of `run_ids` that are fully traced. Vacuously 1.0 for an empty sequence."""
    if not run_ids:
        return 1.0
    checks = [check_run(conn, rid, traces_dir=traces_dir) for rid in run_ids]
    return sum(1 for c in checks if c.fully_traced) / len(checks)
