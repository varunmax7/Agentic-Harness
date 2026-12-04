import pytest

from roc.harness.action_log import ActionLog
from roc.harness.db import connect


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "harness.db")


def test_start_is_insert_or_ignore(conn):
    log = ActionLog(conn)
    log.start("idem-1", "APR-1", "restart_job", {"job_id": "x"})
    log.start("idem-1", "APR-1", "restart_job", {"job_id": "x"})
    count = conn.execute(
        "SELECT COUNT(*) c FROM action_log WHERE idempotency_key = 'idem-1'"
    ).fetchone()["c"]
    assert count == 1


def test_get_returns_none_for_missing_key(conn):
    log = ActionLog(conn)
    assert log.get("nope") is None


def test_start_then_finish_round_trips(conn):
    log = ActionLog(conn)
    log.start("idem-1", "APR-1", "restart_job", {"job_id": "x"})
    entry = log.get("idem-1")
    assert entry.status == "started"
    assert entry.result is None

    log.finish("idem-1", True, {"ok": True})
    entry = log.get("idem-1")
    assert entry.status == "succeeded"
    assert entry.result == {"ok": True}
    assert entry.args == {"job_id": "x"}


def test_finish_failed_records_failed_status(conn):
    log = ActionLog(conn)
    log.start("idem-1", "APR-1", "restart_job", {})
    log.finish("idem-1", False, {"error": "timeout"})
    entry = log.get("idem-1")
    assert entry.status == "failed"
    assert entry.result == {"error": "timeout"}
