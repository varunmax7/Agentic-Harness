"""The Postgres backend (ADR 0009), against a real Postgres.

Skipped unless `ROC_TEST_DATABASE_URL` is set — a unit test must never need a database or a
network (CLAUDE.md), so this is opt-in and `make check` does not run it:

    docker compose up -d postgres
    ROC_TEST_DATABASE_URL=postgresql://roc:roc@127.0.0.1:5433/roc uv run pytest -m integration \
        tests/integration/test_postgres_backend.py

What matters here is not "does psycopg work" but that the three invariants the harness store
carries survive the dialect change: the audit chain stays unforked and verifiable (§9.12.3),
a re-emitted side-effect event is still a no-op (I3/I4), and a decided approval stays decided
(I9). The concurrency test is the one that earns the advisory lock in `begin_immediate`.
"""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest

from roc.domain.approval import ApprovalDecision
from roc.domain.ids import canonical_json
from roc.domain.plan import PlanStep, RemediationPlan
from roc.harness import audit
from roc.harness.approvals import ApprovalsStore, build_request
from roc.harness.audit import NullAuditCtx
from roc.harness.db import connect
from roc.harness.errors import AuditTampered

pytestmark = pytest.mark.integration

DSN = os.environ.get("ROC_TEST_DATABASE_URL")
needs_pg = pytest.mark.skipif(not DSN, reason="set ROC_TEST_DATABASE_URL to run the Postgres tests")

TABLES = ("audit_events", "approvals", "action_log", "runs", "incidents")


def _fresh_conn():
    """A connection onto an empty store.

    `TRUNCATE … RESTART IDENTITY`, not `DELETE`: Postgres keeps the identity sequence's
    high-water mark across deletes, so `audit_events.seq` would carry over from the previous
    test and the chain/seq assertions below would depend on execution order.
    """
    conn = connect(Path("/nonexistent"), database_url=DSN)
    conn.execute(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY")
    return conn


@pytest.fixture
def pg():
    conn = _fresh_conn()
    yield conn
    conn.close()


def _ctx(**kw):
    return NullAuditCtx(run_id="run-pg", thread_id="thr-pg", incident_id="INC-pg", **kw)


@needs_pg
def test_schema_applies_and_the_chain_verifies(pg) -> None:
    for i in range(5):
        audit.emit(pg, "tool_called", {"i": i}, "agent", _ctx(), event_id=f"evt-{i}")
    assert audit.verify(pg) == 5
    seqs = [r["seq"] for r in pg.execute("SELECT seq FROM audit_events ORDER BY seq").fetchall()]
    assert seqs == [1, 2, 3, 4, 5], "the identity column must behave like SQLite's rowid alias"


@needs_pg
def test_a_re_emitted_event_id_is_ignored_not_duplicated(pg) -> None:
    """`INSERT OR IGNORE` → `ON CONFLICT DO NOTHING`: crash re-execution must not double-log
    a side-effect event (I3/I4)."""
    audit.emit(pg, "action_succeeded", {"n": 1}, "agent", _ctx(), event_id="action_succeeded:k")
    audit.emit(pg, "action_succeeded", {"n": 2}, "agent", _ctx(), event_id="action_succeeded:k")
    rows = pg.execute("SELECT payload_json FROM audit_events").fetchall()
    assert len(rows) == 1
    assert canonical_json({"n": 1}) == rows[0]["payload_json"], "the first write wins"
    assert audit.verify(pg) == 1


@needs_pg
def test_tampering_is_detected_on_postgres_too(pg) -> None:
    for i in range(4):
        audit.emit(pg, "tool_called", {"i": i}, "agent", _ctx(), event_id=f"evt-{i}")
    pg.execute(
        "UPDATE audit_events SET payload_json = ? WHERE event_id = ?", ('{"i": 99}', "evt-1")
    )
    with pytest.raises(AuditTampered) as caught:
        audit.verify(pg)
    assert caught.value.args[0].endswith("seq=2"), "it must name the row that broke"


@needs_pg
def test_concurrent_writers_do_not_fork_the_hash_chain(pg) -> None:
    """The reason `begin_immediate` takes `pg_advisory_xact_lock` on Postgres.

    `audit.emit` reads the chain's last hash and then inserts. SQLite's `BEGIN IMMEDIATE`
    takes the write lock before the read, so two writers serialise. A plain Postgres `BEGIN`
    would let both read the same `prev_hash` and both insert — two rows claiming the same
    predecessor, which is a forked chain `verify()` then rejects. Eight writers on their own
    connections, 10 events each, is enough to hit that window reliably.
    """
    writers, per_writer = 8, 10

    def write(worker: int) -> None:
        conn = connect(Path("/nonexistent"), database_url=DSN)  # its own connection, as in prod
        try:
            for i in range(per_writer):
                audit.emit(
                    conn,
                    "tool_called",
                    {"w": worker, "i": i},
                    "agent",
                    _ctx(),
                    event_id=f"evt-{worker}-{i}",
                )
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=writers) as pool:
        list(pool.map(write, range(writers)))

    total = pg.execute("SELECT COUNT(*) AS c FROM audit_events").fetchone()["c"]
    assert total == writers * per_writer

    distinct_prev = pg.execute(
        "SELECT COUNT(DISTINCT prev_hash) AS c FROM audit_events"
    ).fetchone()["c"]
    assert distinct_prev == total, "every row must claim a distinct predecessor — no fork"
    assert audit.verify(pg) == total


@needs_pg
def test_approval_decided_once_stays_decided(pg) -> None:
    """I9 across the dialect change: the second decision returns the first, not an overwrite."""
    plan = RemediationPlan(
        plan_id="INC-pg-P1",
        attempt=1,
        runbook_id="RB-07",
        steps=[
            PlanStep(kind="action", tool="rerun_job", args={"job_id": "x"}, rationale="r", index=0)
        ],
        expected_outcome="ok",
        rollback="revert",
    )
    store = ApprovalsStore(pg)
    req = build_request({"incident_id": "INC-pg", "thread_id": "thr-pg"}, plan)
    store.ensure_requested(req, _ctx())
    store.ensure_requested(req, _ctx())
    assert pg.execute("SELECT COUNT(*) AS c FROM approvals").fetchone()["c"] == 1

    first = store.record_decision(
        ApprovalDecision(
            approval_id=req.approval_id,
            decision="approved",
            approver="alice",
            decided_at=datetime.now(UTC),
        ),
        _ctx(),
    )
    second = store.record_decision(
        ApprovalDecision(
            approval_id=req.approval_id,
            decision="rejected",
            approver="bob",
            decided_at=datetime.now(UTC),
        ),
        _ctx(),
    )
    assert (first.decision, second.decision) == ("approved", "approved")
    assert second.approver == "alice"
    assert store.is_approved(req.approval_id, req.actions[0].action_hash) is True
    assert store.is_approved(req.approval_id, "not-the-bound-hash") is False
    decisions = pg.execute(
        "SELECT COUNT(*) AS c FROM audit_events WHERE event_type = ?", ("approval_decision",)
    ).fetchone()["c"]
    assert decisions == 1


@needs_pg
def test_a_run_resolves_with_its_store_and_checkpoints_in_postgres(tmp_path, monkeypatch) -> None:
    """The deployed shape, end to end: graph state and harness store both in Postgres.

    This is what makes container hosting viable — with checkpoints in a table rather than a
    file, the process that resumes a thread no longer has to be on the machine that crashed.
    `roc eval` is excluded from this on purpose (I10), which the next test covers.
    """
    from roc.eval.traces import check_run
    from roc.runtime.runner import RunStatus, run_scenario

    _fresh_conn().close()
    monkeypatch.setenv("ROC_DATABASE_URL", str(DSN))
    monkeypatch.setenv("ROC_VAR_DIR", str(tmp_path))
    monkeypatch.setenv("ROC_TRACING", "jsonl")

    result = run_scenario("S01", approver="auto", llm_mode="oracle", var_dir=tmp_path)
    assert result.status is RunStatus.RESOLVED
    assert not (tmp_path / "checkpoints.db").exists(), "graph state belongs in Postgres here"

    conn = connect(Path("/nonexistent"), database_url=DSN)
    try:
        rows = conn.execute(
            "SELECT event_type FROM audit_events WHERE run_id = ? AND traceable = 1",
            (result.run_cfg.run_id,),
        ).fetchall()
        assert len(rows) > 0
        assert audit.verify(conn) > 0
        assert (
            conn.execute(
                "SELECT status FROM runs WHERE thread_id = ?", (result.thread_id,)
            ).fetchone()["status"]
            == "RESOLVED"
        )
        # I11 still holds with the store in Postgres: spans ⊇ traceable events.
        assert check_run(conn, result.run_cfg.run_id, traces_dir=tmp_path / "traces").fully_traced
    finally:
        conn.close()


@needs_pg
def test_an_eval_run_stays_on_sqlite_even_with_a_dsn_set(tmp_path, monkeypatch) -> None:
    """I10: `roc eval` reads each run's rows back from its own `var_dir`. If a `run_set_id`
    run followed `ROC_DATABASE_URL`, 80 matrix runs would share one store and the matrix
    would grade against an empty file."""
    from roc.runtime.runner import run_scenario

    _fresh_conn().close()
    monkeypatch.setenv("ROC_DATABASE_URL", str(DSN))
    monkeypatch.setenv("ROC_VAR_DIR", str(tmp_path))

    result = run_scenario(
        "S01",
        approver="auto",
        llm_mode="oracle",
        run_set_id="rs-pg-isolation-test",
        cell="f0-on",
        var_dir=tmp_path / "run",
    )
    assert (tmp_path / "run" / "harness.db").exists(), "the eval run wrote its own file"

    conn = connect(Path("/nonexistent"), database_url=DSN)
    try:
        in_postgres = conn.execute(
            "SELECT COUNT(*) AS c FROM runs WHERE thread_id = ?", (result.thread_id,)
        ).fetchone()["c"]
    finally:
        conn.close()
    assert in_postgres == 0, "an eval run must leave the shared Postgres untouched"


@needs_pg
def test_the_schema_shuts_a_rest_api_out_of_these_tables(pg) -> None:
    """Row-level security on every harness table, with no policies (ADR 0009).

    Found on a real Supabase project: tables created by raw DDL do *not* get RLS (only
    dashboard-created ones do), so the project's **publishable** key — public by design, and
    shipped inside the console's JS bundle — could read every audit row and `PATCH` an
    approval to "approved". That forges a human decision (I2) and rewrites the tamper-evident
    chain. RLS with no policies denies PostgREST's `anon`/`authenticated` roles everything,
    while the harness is unaffected because it owns the tables and Postgres exempts a table's
    owner from RLS.
    """
    from roc.harness.db import HARNESS_TABLES

    rows = pg.execute(
        "SELECT relname, relrowsecurity FROM pg_class WHERE relname = ANY(?)",
        (list(HARNESS_TABLES),),
    ).fetchall()
    found = {r["relname"]: r["relrowsecurity"] for r in rows}
    assert set(found) == set(HARNESS_TABLES), f"missing tables: {set(HARNESS_TABLES) - set(found)}"
    unprotected = [name for name, enabled in found.items() if not enabled]
    assert unprotected == [], f"RLS off — a Data API could read/write these: {unprotected}"

    # The owner must still be able to work, or the harness locks itself out.
    audit.emit(pg, "tool_called", {}, "agent", _ctx(), event_id="rls-check")
    assert audit.verify(pg) == 1
