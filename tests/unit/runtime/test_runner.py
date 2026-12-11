"""Runner v1: durable checkpoints, the `runs` table, and resume/decide across a fresh
`HarnessDeps` (simulating what a separate `roc resume`/`roc approve` process would see)."""

from pathlib import Path
from typing import Any

import pytest

from roc.harness.db import connect
from roc.runtime.runner import (
    NoSuchRun,
    RunStatus,
    decide_approval,
    load_run_config,
    resume_run,
    run_scenario,
)


def test_run_persists_the_run_config_in_the_runs_table(tmp_path: Path) -> None:
    result = run_scenario("S01", approver="auto", llm_mode="oracle", var_dir=tmp_path)

    loaded = load_run_config(result.thread_id, var_dir=tmp_path)
    assert loaded.scenario_id == "S01"
    assert loaded.run_id == result.run_cfg.run_id

    conn = connect(tmp_path / "harness.db")
    try:
        row = conn.execute(
            "SELECT status FROM runs WHERE thread_id = ?", (result.thread_id,)
        ).fetchone()
    finally:
        conn.close()
    assert row["status"] == "RESOLVED"


def test_run_scenario_threads_run_set_id_cell_and_repeat_onto_the_run_config(
    tmp_path: Path,
) -> None:
    """P9.3's eval matrix needs these recorded on the RunConfig it gets back."""
    result = run_scenario(
        "S01",
        approver="auto",
        llm_mode="oracle",
        run_set_id="rs-matrix-20261207-0000",
        cell="f0-on",
        repeat=2,
        var_dir=tmp_path,
    )
    assert result.run_cfg.run_set_id == "rs-matrix-20261207-0000"
    assert result.run_cfg.cell == "f0-on"
    assert result.run_cfg.repeat == 2

    loaded = load_run_config(result.thread_id, var_dir=tmp_path)
    assert loaded.run_set_id == "rs-matrix-20261207-0000"
    assert loaded.cell == "f0-on"


def test_load_run_config_raises_for_an_unknown_thread(tmp_path: Path) -> None:
    (tmp_path / "harness.db").parent.mkdir(parents=True, exist_ok=True)
    connect(tmp_path / "harness.db").close()  # create an empty-but-real harness.db
    with pytest.raises(NoSuchRun):
        load_run_config("thr-does-not-exist", var_dir=tmp_path)


def test_human_approver_pauses_and_records_runs_status(tmp_path: Path) -> None:
    result = run_scenario("S01", approver="human", llm_mode="oracle", var_dir=tmp_path)

    assert result.status is RunStatus.AWAITING_APPROVAL
    assert result.state["status"] == "PLANNING"

    conn = connect(tmp_path / "harness.db")
    try:
        row = conn.execute(
            "SELECT status FROM runs WHERE thread_id = ?", (result.thread_id,)
        ).fetchone()
    finally:
        conn.close()
    assert row["status"] == "AWAITING_APPROVAL"


def test_resume_from_a_fresh_deps_instance_after_awaiting_approval(tmp_path: Path) -> None:
    """Simulates two processes: the first pauses for approval, the second (a fresh
    `HarnessDeps` built only from the thread id, as `roc resume` would) approves and finishes."""
    from datetime import UTC, datetime

    from roc.domain.approval import ApprovalDecision
    from roc.graph.deps import build_deps
    from roc.harness.context import RunCtx

    paused = run_scenario("S01", approver="human", llm_mode="oracle", var_dir=tmp_path)
    assert paused.status is RunStatus.AWAITING_APPROVAL

    run_cfg = load_run_config(paused.thread_id, var_dir=tmp_path)
    deps = build_deps(run_cfg, var_dir=tmp_path)
    try:
        request = deps.approvals.pending_for(paused.thread_id)
        assert request is not None
        ctx = RunCtx(
            run_id=run_cfg.run_id,
            thread_id=run_cfg.thread_id,
            incident_id=run_cfg.incident_id,
            plan_id=request.plan_id,
            approval_id=request.approval_id,
            runbook_id=request.runbook_id,
        )
        deps.approvals.record_decision(
            ApprovalDecision(
                approval_id=request.approval_id,
                decision="approved",
                approver="tester@example.com",
                comment="looks right",
                decided_at=datetime.now(UTC),
            ),
            ctx,
        )
    finally:
        deps.close()

    resumed = resume_run(paused.thread_id, var_dir=tmp_path)
    assert resumed.status is RunStatus.RESOLVED
    assert resumed.run_cfg.run_id == paused.run_cfg.run_id  # same run, same world


def test_decide_approval_records_and_resumes_in_one_call(tmp_path: Path) -> None:
    paused = run_scenario("S01", approver="human", llm_mode="oracle", var_dir=tmp_path)
    conn = connect(tmp_path / "harness.db")
    try:
        approval_id = conn.execute(
            "SELECT approval_id FROM approvals WHERE thread_id = ?", (paused.thread_id,)
        ).fetchone()["approval_id"]
    finally:
        conn.close()

    result = decide_approval(
        approval_id,
        "approved",
        approver="tester@example.com",
        comment="go ahead",
        var_dir=tmp_path,
    )
    assert result.status is RunStatus.RESOLVED
    assert result.thread_id == paused.thread_id


def test_decide_approval_rejected_feeds_back_to_planning_or_escalates(tmp_path: Path) -> None:
    paused = run_scenario("X01", approver="human", llm_mode="oracle", var_dir=tmp_path)
    conn = connect(tmp_path / "harness.db")
    try:
        approval_id = conn.execute(
            "SELECT approval_id FROM approvals WHERE thread_id = ?", (paused.thread_id,)
        ).fetchone()["approval_id"]
    finally:
        conn.close()

    result = decide_approval(
        approval_id, "rejected", approver="tester@example.com", comment="no", var_dir=tmp_path
    )
    assert result.status in (RunStatus.ESCALATED, RunStatus.AWAITING_APPROVAL)


def test_decide_approval_raises_for_an_unknown_approval_id(tmp_path: Path) -> None:
    (tmp_path).mkdir(parents=True, exist_ok=True)
    connect(tmp_path / "harness.db").close()
    with pytest.raises(NoSuchRun):
        decide_approval("APR-does-not-exist", "approved", approver="tester", var_dir=tmp_path)


def test_resume_on_an_already_terminal_thread_is_a_no_op(tmp_path: Path) -> None:
    result = run_scenario("S01", approver="auto", llm_mode="oracle", var_dir=tmp_path)
    assert result.status is RunStatus.RESOLVED

    resumed = resume_run(result.thread_id, var_dir=tmp_path)
    assert resumed.status is RunStatus.RESOLVED
    assert resumed.state["report"]["incident_id"] == result.state["report"]["incident_id"]


def test_resume_a_second_time_does_not_duplicate_the_approval_request(tmp_path: Path) -> None:
    """I4: re-entering approval_gate on resume must not create a second request row."""
    paused = run_scenario("S01", approver="human", llm_mode="oracle", var_dir=tmp_path)
    resume_run(paused.thread_id, var_dir=tmp_path)  # still paused, no decision recorded
    resume_run(paused.thread_id, var_dir=tmp_path)

    conn = connect(tmp_path / "harness.db")
    try:
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM approvals WHERE thread_id = ?", (paused.thread_id,)
        ).fetchone()["n"]
        events = conn.execute(
            "SELECT COUNT(*) AS n FROM audit_events "
            "WHERE event_type = 'approval_requested' AND thread_id = ?",
            (paused.thread_id,),
        ).fetchone()["n"]
    finally:
        conn.close()
    assert count == 1
    assert events == 1


def test_on_node_callback_fires_for_every_node_in_order(tmp_path: Path) -> None:
    seen: list[str] = []

    def record(node: str, update: dict[str, Any]) -> None:
        seen.append(node)

    run_scenario("S01", approver="auto", llm_mode="oracle", var_dir=tmp_path, on_node=record)

    assert seen[0] == "intake"
    assert seen[-1] == "write_report"
    assert "approval_gate" in seen
    assert "execute" in seen


# --------------------------------------------------------- tracing per invocation (§9.12.1)


def test_an_eval_run_is_traced_even_when_tracing_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run set is the evidence `roc eval gate`'s trace-completeness criterion is computed
    from (§9.13.4), so `ROC_TRACING=off` is upgraded to `jsonl` for a run carrying a
    `run_set_id` — and left alone for an interactive run."""
    monkeypatch.setenv("ROC_VAR_DIR", str(tmp_path))
    monkeypatch.setenv("ROC_TRACING", "off")

    interactive = run_scenario("S01", approver="auto", llm_mode="oracle", var_dir=tmp_path)
    assert not (tmp_path / "traces").exists(), "ROC_TRACING=off is honoured for a real run"

    evaluated = run_scenario(
        "S01",
        approver="auto",
        llm_mode="oracle",
        run_set_id="rs-matrix-20261211-0000",
        cell="f0-on",
        var_dir=tmp_path,
    )
    assert (tmp_path / "traces" / f"{evaluated.run_cfg.run_id}.jsonl").exists()
    assert not (tmp_path / "traces" / f"{interactive.run_cfg.run_id}.jsonl").exists()

    from roc.eval.traces import check_run

    conn = connect(tmp_path / "harness.db")
    try:
        check = check_run(conn, evaluated.run_cfg.run_id, traces_dir=tmp_path / "traces")
    finally:
        conn.close()
    assert check.fully_traced, check.missing_event_ids


def test_the_decision_recorded_before_a_resume_is_traced_into_the_runs_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`decide` records the decision before the graph resumes (I9), so without a root span of
    its own that `approval_decision` event would have no span carrying its id (§9.12.4)."""
    monkeypatch.setenv("ROC_VAR_DIR", str(tmp_path))
    monkeypatch.setenv("ROC_TRACING", "jsonl")

    paused = run_scenario("S01", approver="human", llm_mode="oracle", var_dir=tmp_path)
    conn = connect(tmp_path / "harness.db")
    try:
        approval_id = conn.execute(
            "SELECT approval_id FROM approvals WHERE thread_id = ?", (paused.thread_id,)
        ).fetchone()["approval_id"]
    finally:
        conn.close()

    result = decide_approval(
        approval_id, "approved", approver="tester@example.com", var_dir=tmp_path
    )
    assert result.status is RunStatus.RESOLVED

    from roc.eval.traces import check_run

    conn = connect(tmp_path / "harness.db")
    try:
        check = check_run(conn, result.run_cfg.run_id, traces_dir=tmp_path / "traces")
    finally:
        conn.close()
    assert check.fully_traced, check.missing_event_ids
