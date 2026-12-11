import pytest

from roc.harness.audit import GENESIS_HASH, NullAuditCtx, export, tail, verify
from roc.harness.audit import emit as audit_emit
from roc.harness.db import connect
from roc.harness.errors import AuditTampered


def make_ctx(**overrides):
    return NullAuditCtx(**overrides)


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "harness.db")


def test_genesis_prev_hash(conn):
    audit_emit(conn, "run_completed", {"ok": True}, "system", make_ctx())
    row = conn.execute("SELECT prev_hash FROM audit_events WHERE seq = 1").fetchone()
    assert row["prev_hash"] == GENESIS_HASH


def test_hash_chain_links_rows(conn):
    audit_emit(conn, "alert_received", {"n": 1}, "system", make_ctx())
    audit_emit(conn, "alert_received", {"n": 2}, "system", make_ctx())
    rows = conn.execute("SELECT seq, prev_hash, hash FROM audit_events ORDER BY seq").fetchall()
    assert rows[1]["prev_hash"] == rows[0]["hash"]


def test_verify_passes_on_clean_chain(conn):
    for i in range(5):
        audit_emit(conn, "alert_received", {"n": i}, "system", make_ctx())
    assert verify(conn) == 5


def test_verify_detects_tampering(conn):
    audit_emit(conn, "alert_received", {"n": 1}, "system", make_ctx())
    audit_emit(conn, "alert_received", {"n": 2}, "system", make_ctx())
    conn.execute("UPDATE audit_events SET payload_json = '{\"n\":999}' WHERE seq = 1")
    with pytest.raises(AuditTampered) as exc_info:
        verify(conn)
    assert exc_info.value.seq == 1


def test_deterministic_event_id_dedupes_on_replay(conn):
    ctx = make_ctx(thread_id="thr-1")
    eid = audit_emit(
        conn,
        "approval_requested",
        {"id": "APR-1"},
        "agent",
        ctx,
        event_id="approval_requested:APR-1",
    )
    eid2 = audit_emit(
        conn,
        "approval_requested",
        {"id": "APR-1"},
        "agent",
        ctx,
        event_id="approval_requested:APR-1",
    )
    assert eid == eid2
    count = conn.execute(
        "SELECT COUNT(*) AS c FROM audit_events WHERE event_id = ?", (eid,)
    ).fetchone()["c"]
    assert count == 1


def test_traceable_flag_matches_spec(conn):
    audit_emit(conn, "tool_called", {}, "agent", make_ctx(), event_id="tool_called:1")
    audit_emit(conn, "fault_injected", {}, "system", make_ctx(), event_id="fault_injected:1")
    rows = {
        row["event_type"]: row["traceable"]
        for row in conn.execute("SELECT event_type, traceable FROM audit_events").fetchall()
    }
    assert rows["tool_called"] == 1
    assert rows["fault_injected"] == 0


def test_tail_filters_by_thread_and_orders_oldest_first(conn):
    audit_emit(conn, "alert_received", {"n": 1}, "system", make_ctx(thread_id="thr-A"))
    audit_emit(conn, "alert_received", {"n": 2}, "system", make_ctx(thread_id="thr-B"))
    audit_emit(conn, "alert_received", {"n": 3}, "system", make_ctx(thread_id="thr-A"))
    rows = tail(conn, thread_id="thr-A")
    assert [r["payload_json"] for r in rows] == ['{"n":1}', '{"n":3}']


def test_export_writes_jsonl_since_seq(conn, tmp_path):
    for i in range(3):
        audit_emit(conn, "alert_received", {"n": i}, "system", make_ctx())
    out = tmp_path / "events.jsonl"
    count = export(conn, out, since=1)
    assert count == 2
    lines = out.read_text().splitlines()
    assert len(lines) == 2


# ------------------------------------------------- I11: the row carries its span's ids


def test_event_emitted_inside_a_span_records_that_spans_ids(conn, tmp_path):
    """I11's second clause. The console's trace-id copy button and Phoenix link (§9.14.3)
    read these columns, and `RunCtx` leaves them unset everywhere, so without this they are
    NULL on every row."""
    from roc.harness import telemetry
    from roc.settings import RocSettings

    telemetry.init_tracing(RocSettings(var_dir=tmp_path, tracing="jsonl"))
    with telemetry.span("report.write") as sp:
        audit_emit(conn, "report_written", {}, "agent", make_ctx(run_id="run-1"))
        expected = sp.get_span_context()

    row = conn.execute("SELECT trace_id, span_id, traceable FROM audit_events").fetchone()
    assert row["traceable"] == 1
    assert row["trace_id"] == format(expected.trace_id, "032x")
    assert row["span_id"] == format(expected.span_id, "016x")
    assert verify(conn) == 1, "the ids are inside the hash chain, which must still verify"


def test_an_explicit_ctx_id_wins_over_the_current_span(conn, tmp_path):
    from roc.harness import telemetry
    from roc.settings import RocSettings

    telemetry.init_tracing(RocSettings(var_dir=tmp_path, tracing="jsonl"))
    with telemetry.span("report.write"):
        audit_emit(
            conn,
            "report_written",
            {},
            "agent",
            make_ctx(run_id="run-1", trace_id="deadbeef" * 4, span_id="feedface" * 2),
        )

    row = conn.execute("SELECT trace_id, span_id FROM audit_events").fetchone()
    assert row["trace_id"] == "deadbeef" * 4
    assert row["span_id"] == "feedface" * 2


def test_event_emitted_outside_any_span_records_no_ids(conn):
    """`roc audit`-style emissions with no run and no trace must stay NULL, not invent ids."""
    audit_emit(conn, "halt_set", {}, "system", make_ctx())
    row = conn.execute("SELECT trace_id, span_id FROM audit_events").fetchone()
    assert row["trace_id"] is None
    assert row["span_id"] is None
