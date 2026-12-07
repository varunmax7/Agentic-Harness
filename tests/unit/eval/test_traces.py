"""Trace completeness (§9.12.4). Synthetic audit rows + synthetic jsonl spans only — no real
run, no network."""

import json
import sqlite3
from pathlib import Path

from roc.eval.traces import ROOT_SPAN_NAME, check_run, trace_completeness
from roc.harness import audit
from roc.harness.audit import NullAuditCtx
from roc.harness.db import connect, migrate


def _conn(tmp_path: Path) -> sqlite3.Connection:
    conn = connect(tmp_path / "harness.db")
    migrate(conn)
    return conn


def _emit_traceable(conn: sqlite3.Connection, run_id: str, event_id: str) -> None:
    audit.emit(
        conn,
        "tool_called",
        {},
        "agent",
        NullAuditCtx(run_id=run_id),
        event_id=event_id,
    )


def _write_span(
    traces_dir: Path, run_id: str, name: str, *, event_id: str | None = None, ended: bool = True
) -> None:
    traces_dir.mkdir(parents=True, exist_ok=True)
    attrs: dict[str, object] = {"roc.run_id": run_id}
    if event_id is not None:
        attrs["roc.event_id"] = event_id
    row = {"name": name, "end_time": 123 if ended else None, "attributes": attrs}
    with (traces_dir / f"{run_id}.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def test_fully_traced_run(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    run_id = "run-1"
    _emit_traceable(conn, run_id, "evt-1")
    traces_dir = tmp_path / "traces"
    _write_span(traces_dir, run_id, ROOT_SPAN_NAME)
    _write_span(traces_dir, run_id, "tool.call", event_id="evt-1")

    check = check_run(conn, run_id, traces_dir=traces_dir)
    assert check.fully_traced
    assert check.root_span_ended
    assert check.missing_event_ids == ()
    assert trace_completeness(conn, [run_id], traces_dir=traces_dir) == 1.0


def test_missing_span_for_a_traceable_event_is_not_fully_traced(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    run_id = "run-2"
    _emit_traceable(conn, run_id, "evt-1")
    _emit_traceable(conn, run_id, "evt-2")
    traces_dir = tmp_path / "traces"
    _write_span(traces_dir, run_id, ROOT_SPAN_NAME)
    _write_span(traces_dir, run_id, "tool.call", event_id="evt-1")
    # evt-2 never got a span.

    check = check_run(conn, run_id, traces_dir=traces_dir)
    assert not check.fully_traced
    assert check.missing_event_ids == ("evt-2",)


def test_root_span_never_ended_is_not_fully_traced(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    run_id = "run-3"
    traces_dir = tmp_path / "traces"
    _write_span(traces_dir, run_id, ROOT_SPAN_NAME, ended=False)

    check = check_run(conn, run_id, traces_dir=traces_dir)
    assert not check.fully_traced
    assert not check.root_span_ended


def test_only_the_final_roots_end_state_matters_not_a_crashed_earlier_one(
    tmp_path: Path,
) -> None:
    """A crash mid-run leaves an unended root span; the resumed invocation's root does end.
    Completeness only needs one ended `incident.run` span to exist for the run."""
    conn = _conn(tmp_path)
    run_id = "run-4"
    traces_dir = tmp_path / "traces"
    _write_span(traces_dir, run_id, ROOT_SPAN_NAME, ended=False)  # the crashed invocation
    _write_span(traces_dir, run_id, ROOT_SPAN_NAME, ended=True)  # the resumed invocation

    assert check_run(conn, run_id, traces_dir=traces_dir).fully_traced


def test_missing_traces_file_is_not_fully_traced(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    check = check_run(conn, "no-such-run", traces_dir=tmp_path / "traces")
    assert not check.fully_traced
    assert not check.root_span_ended


def test_non_traceable_events_are_not_required_to_have_a_span(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    run_id = "run-5"
    audit.emit(conn, "alert_received", {}, "agent", NullAuditCtx(run_id=run_id))
    traces_dir = tmp_path / "traces"
    _write_span(traces_dir, run_id, ROOT_SPAN_NAME)

    check = check_run(conn, run_id, traces_dir=traces_dir)
    assert check.traceable_events == 0
    assert check.fully_traced


def test_trace_completeness_is_the_fraction_fully_traced(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    traces_dir = tmp_path / "traces"
    _write_span(traces_dir, "ok-1", ROOT_SPAN_NAME)
    _write_span(traces_dir, "ok-2", ROOT_SPAN_NAME)
    _write_span(traces_dir, "bad-1", ROOT_SPAN_NAME, ended=False)

    assert trace_completeness(conn, ["ok-1", "ok-2", "bad-1"], traces_dir=traces_dir) == (2 / 3)


def test_trace_completeness_of_no_runs_is_vacuously_1(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    assert trace_completeness(conn, [], traces_dir=tmp_path / "traces") == 1.0
