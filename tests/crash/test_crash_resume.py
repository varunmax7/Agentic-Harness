"""CR1–CR5 (implementation.md §9.8.6, P6.4).

Each case kills a real process at a specific line with `ROC_CRASH_AT`, then recovers the run
from a *fresh* process with `roc resume` (and `roc approve` for CR1), and asserts what must
hold afterwards. Everything runs in a per-test `ROC_VAR_DIR` with `ROC_LLM_MODE=oracle` and
faults `none`, so the only variable is where the process died.

The point of each assertion is that the world was changed at most once: the action log and the
idempotency key are what make a resumed write a replay instead of a second write.
"""

import json
import os
import re
import sqlite3
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.crash

CRASH_EXIT_CODE = 137  # SIGKILL-style, per §9.8.6
THREAD_RE = re.compile(r"thread_id=(\S+)")


def _env(var_dir: Path, **extra: str) -> dict[str, str]:
    return {
        **os.environ,
        "ROC_VAR_DIR": str(var_dir),
        "ROC_LLM_MODE": "oracle",
        "ROC_TRACING": "off",
        **extra,
    }


def _roc(*args: str, var_dir: Path, **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["uv", "run", "roc", *args],
        env=_env(var_dir, **extra),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def _crash_run(
    scenario: str, crash_at: str, var_dir: Path, *, approver: str = "auto", tracing: str = "off"
) -> str:
    """Start a run that is expected to die at `crash_at`. Returns its thread id."""
    proc = _roc(
        "run",
        "--scenario",
        scenario,
        "--approver",
        approver,
        var_dir=var_dir,
        ROC_CRASH_AT=crash_at,
        ROC_TRACING=tracing,
    )
    assert proc.returncode == CRASH_EXIT_CODE, (
        f"expected the process to die at {crash_at} with {CRASH_EXIT_CODE}, "
        f"got {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    match = THREAD_RE.search(proc.stdout)
    assert match, f"the run must print its thread id before it can crash:\n{proc.stdout}"

    marker = var_dir / "crash" / f"{match.group(1)}.{crash_at}"
    assert marker.exists(), f"{crash_at} should have left its marker at {marker}"
    return match.group(1)


def _query(var_dir: Path, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
    conn = sqlite3.connect(var_dir / "harness.db")
    conn.row_factory = sqlite3.Row
    try:
        return list(conn.execute(sql, params).fetchall())
    finally:
        conn.close()


def _world_rows(var_dir: Path, thread_id: str, sql: str) -> list[sqlite3.Row]:
    run_config = json.loads(
        _query(var_dir, "SELECT run_config_json FROM runs WHERE thread_id = ?", (thread_id,))[0][
            "run_config_json"
        ]
    )
    conn = sqlite3.connect(var_dir / "runs" / run_config["run_id"] / "world.db")
    conn.row_factory = sqlite3.Row
    try:
        return list(conn.execute(sql).fetchall())
    finally:
        conn.close()


def _agent_reruns(var_dir: Path, thread_id: str, job_id: str) -> int:
    rows = _world_rows(
        var_dir,
        thread_id,
        f"SELECT COUNT(*) AS n FROM job_runs WHERE trigger = 'agent' AND job_id = '{job_id}'",
    )
    return int(rows[0]["n"])


def _assert_recovered_cleanly(var_dir: Path, thread_id: str) -> None:
    """What every case must hold: terminal RESOLVED, an intact audit chain, and an approval
    that was requested and decided exactly once."""
    runs = _query(var_dir, "SELECT status FROM runs WHERE thread_id = ?", (thread_id,))
    assert runs[0]["status"] == "RESOLVED"

    verify = _roc("audit", "verify", var_dir=var_dir)
    assert verify.returncode == 0, verify.stdout + verify.stderr
    assert "OK" in verify.stdout

    approvals = _query(var_dir, "SELECT status FROM approvals WHERE thread_id = ?", (thread_id,))
    assert len(approvals) == 1, "the approval must be requested exactly once (I4)"
    assert approvals[0]["status"] == "approved"

    requested = _query(
        var_dir,
        "SELECT COUNT(*) AS n FROM audit_events WHERE event_type = 'approval_requested' "
        "AND thread_id = ?",
        (thread_id,),
    )
    assert requested[0]["n"] == 1
    decisions = _query(
        var_dir,
        "SELECT COUNT(*) AS n FROM audit_events WHERE event_type = 'approval_decision' "
        "AND thread_id = ?",
        (thread_id,),
    )
    assert decisions[0]["n"] == 1, "the decision must be recorded exactly once (I9)"


def test_cr1_crash_before_the_interrupt_then_approve(tmp_path: Path) -> None:
    """CR1: dies in approval_gate after the request row exists but before it pauses. Resuming
    must pause again rather than re-asking, and the human approval then carries it through."""
    thread_id = _crash_run("S01", "CR1", tmp_path, approver="human")

    pending = _query(
        tmp_path, "SELECT approval_id, status FROM approvals WHERE thread_id = ?", (thread_id,)
    )
    assert len(pending) == 1, "the request survived the crash"
    assert pending[0]["status"] == "pending"

    resumed = _roc("resume", thread_id, var_dir=tmp_path)
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert "AWAITING_APPROVAL" in resumed.stdout, "resume must pause again, not invent a decision"

    approved = _roc("approve", pending[0]["approval_id"], "--by", "crash-test", var_dir=tmp_path)
    assert approved.returncode == 0, approved.stdout + approved.stderr
    assert "RESOLVED" in approved.stdout

    _assert_recovered_cleanly(tmp_path, thread_id)
    assert _agent_reruns(tmp_path, thread_id, "settlement_batch") == 1


def test_cr2_crash_at_the_entry_of_execute(tmp_path: Path) -> None:
    """CR2: the decision is already recorded and checkpointed; resuming must not ask again."""
    thread_id = _crash_run("S01", "CR2", tmp_path)

    resumed = _roc("resume", thread_id, var_dir=tmp_path)
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert "RESOLVED" in resumed.stdout

    _assert_recovered_cleanly(tmp_path, thread_id)
    assert _agent_reruns(tmp_path, thread_id, "settlement_batch") == 1


def test_cr3_crash_after_the_write_commits_before_the_action_log_finishes(
    tmp_path: Path,
) -> None:
    """CR3: the nastiest one. The write landed in the world but the action log never recorded
    that it finished, so the resumed call must replay the stored result rather than rerun the
    job a second time (I3)."""
    thread_id = _crash_run("S01", "CR3", tmp_path)

    resumed = _roc("resume", thread_id, var_dir=tmp_path)
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert "RESOLVED" in resumed.stdout

    _assert_recovered_cleanly(tmp_path, thread_id)
    assert _agent_reruns(tmp_path, thread_id, "settlement_batch") == 1

    actions = _query(tmp_path, "SELECT idempotency_key, status FROM action_log")
    assert len(actions) == 1
    assert actions[0]["status"] == "succeeded"

    side_effects = _world_rows(tmp_path, thread_id, "SELECT idempotency_key FROM side_effects")
    assert len(side_effects) == 1, "one write, one side effect, however many times it was tried"


def test_cr4_crash_between_two_writes(tmp_path: Path) -> None:
    """CR4: S02's RB-01 purges then reruns. Dying between them must leave the purge applied
    once (replayed on resume) and the rerun applied once."""
    thread_id = _crash_run("S02", "CR4", tmp_path)

    resumed = _roc("resume", thread_id, var_dir=tmp_path)
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert "RESOLVED" in resumed.stdout

    _assert_recovered_cleanly(tmp_path, thread_id)
    assert _agent_reruns(tmp_path, thread_id, "trade_enrichment") == 1

    actions = _query(tmp_path, "SELECT tool, status FROM action_log ORDER BY started_at")
    assert [row["tool"] for row in actions] == ["purge_temp_files", "rerun_job"]
    assert all(row["status"] == "succeeded" for row in actions)

    side_effects = _world_rows(tmp_path, thread_id, "SELECT tool FROM side_effects")
    assert sorted(row["tool"] for row in side_effects) == ["purge_temp_files", "rerun_job"]


def test_cr5_crash_after_the_report_is_written(tmp_path: Path) -> None:
    """CR5: dies after the report files exist but before write_report returns. Resuming must
    end RESOLVED with exactly one report, not a second copy."""
    thread_id = _crash_run("S01", "CR5", tmp_path)

    resumed = _roc("resume", thread_id, var_dir=tmp_path)
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert "RESOLVED" in resumed.stdout

    _assert_recovered_cleanly(tmp_path, thread_id)
    assert _agent_reruns(tmp_path, thread_id, "settlement_batch") == 1

    reports = sorted((tmp_path / "reports").glob("*.md"))
    assert len(reports) == 1, f"one incident, one report: {reports}"
    assert len(sorted((tmp_path / "reports").glob("*.json"))) == 1

    # §9.8.6's CR5 also expects exactly one memory document for the incident (P7): the upsert
    # is keyed on incident_id, so a `write_report` that runs twice across the crash still
    # leaves one document behind, not two.
    from roc.harness.memory.long_term import LongTermMemory

    memory = LongTermMemory.persistent(tmp_path, embeddings="hash")
    hits = memory.collection.get(where={"incident_id": thread_id.removeprefix("thr-")})
    assert len(hits["ids"]) == 1, f"one incident, one memory document: {hits['ids']}"


def test_a_crashed_and_resumed_run_is_still_fully_traced(tmp_path: Path) -> None:
    """§9.12.4 across three processes, with tracing actually on (every case above runs with
    `ROC_TRACING=off`, so none of them exercises it).

    The run dies inside `approval_gate`, a second process resumes it and pauses for the human,
    and a third (`roc approve`) records the decision and carries it to RESOLVED. All three
    append to the same `traces/<run_id>.jsonl`; the crashed invocation's root span never ends,
    so only the final one's has to — and every `traceable=1` audit event any of the three
    emitted must have a span carrying its `roc.event_id`.
    """
    thread_id = _crash_run("S01", "CR1", tmp_path, approver="human", tracing="jsonl")

    approval_id = _query(
        tmp_path, "SELECT approval_id FROM approvals WHERE thread_id = ?", (thread_id,)
    )[0]["approval_id"]

    resumed = _roc("resume", thread_id, var_dir=tmp_path, ROC_TRACING="jsonl")
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert "AWAITING_APPROVAL" in resumed.stdout

    approved = _roc(
        "approve", approval_id, "--by", "crash-test", var_dir=tmp_path, ROC_TRACING="jsonl"
    )
    assert approved.returncode == 0, approved.stdout + approved.stderr
    assert "RESOLVED" in approved.stdout
    _assert_recovered_cleanly(tmp_path, thread_id)

    run_id = json.loads(
        _query(tmp_path, "SELECT run_config_json FROM runs WHERE thread_id = ?", (thread_id,))[0][
            "run_config_json"
        ]
    )["run_id"]

    from roc.eval.traces import check_run
    from roc.harness.db import connect

    conn = connect(tmp_path / "harness.db")
    try:
        check = check_run(conn, run_id, traces_dir=tmp_path / "traces")
    finally:
        conn.close()
    assert check.traceable_events > 0
    assert check.fully_traced, (
        f"{len(check.missing_event_ids)} audit event(s) with no span after a crash and resume: "
        f"{check.missing_event_ids}"
    )
