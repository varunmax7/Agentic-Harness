"""I11 / §9.12.4 end to end: a real run is **fully traced**.

The unit tests pin each span individually; this is the only test that asserts the property the
eval gate actually measures — that for a run driven through the real graph, every `traceable=1`
audit event in `harness.db` has a span in `traces/<run_id>.jsonl` carrying the same
`roc.event_id`, and the root `incident.run` span exists and has ended.

`ROC_LLM_MODE=oracle` + `ROC_EMBEDDINGS=hash` (the suite default) keep it offline; `ROC_VAR_DIR`
points at `tmp_path` so the traces the runner writes land next to the `harness.db` they are
checked against instead of in the repo's `var/`.
"""

from collections import Counter
from pathlib import Path

import pytest

from roc.eval.traces import check_run
from roc.harness.db import connect
from roc.knowledge.scenarios import DEFAULT_SCENARIOS_DIR, load_scenario
from roc.runtime.runner import RunStatus, run_scenario

pytestmark = pytest.mark.integration


@pytest.fixture
def traced_var_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run with jsonl tracing into `tmp_path` (the root conftest turns tracing off again)."""
    monkeypatch.setenv("ROC_VAR_DIR", str(tmp_path))
    monkeypatch.setenv("ROC_TRACING", "jsonl")
    return tmp_path


def _traceable_event_types(var_dir: Path, run_id: str) -> Counter[str]:
    conn = connect(var_dir / "harness.db")
    try:
        rows = conn.execute(
            "SELECT event_type FROM audit_events WHERE run_id = ? AND traceable = 1", (run_id,)
        ).fetchall()
    finally:
        conn.close()
    return Counter(str(row["event_type"]) for row in rows)


def _assert_fully_traced(var_dir: Path, run_id: str) -> None:
    conn = connect(var_dir / "harness.db")
    try:
        check = check_run(conn, run_id, traces_dir=var_dir / "traces")
        # I11's other clause, which §9.12.4's completeness check does not cover: the event
        # also carries the ids of the span it was emitted inside, so the two records join in
        # both directions. The console's trace-id link (§9.14.3) reads these columns.
        untraced_rows = conn.execute(
            "SELECT event_type FROM audit_events "
            "WHERE run_id = ? AND traceable = 1 AND (trace_id IS NULL OR span_id IS NULL)",
            (run_id,),
        ).fetchall()
    finally:
        conn.close()
    assert untraced_rows == [], (
        "traceable audit events with no trace_id/span_id: "
        f"{[r['event_type'] for r in untraced_rows]}"
    )
    assert check.root_span_ended, "the final invocation's incident.run span must exist and end"
    assert check.traceable_events > 0, "a real run emits traceable audit events"
    assert check.missing_event_ids == (), (
        f"{len(check.missing_event_ids)} traceable audit event(s) have no span carrying their "
        f"roc.event_id: {check.missing_event_ids}"
    )
    assert check.fully_traced


def test_a_resolved_run_is_fully_traced(traced_var_dir: Path) -> None:
    result = run_scenario("S01", approver="auto", llm_mode="oracle", var_dir=traced_var_dir)
    assert result.status is RunStatus.RESOLVED

    _assert_fully_traced(traced_var_dir, result.run_cfg.run_id)
    types = _traceable_event_types(traced_var_dir, result.run_cfg.run_id)
    # The five event types P9.2 left untraced, all of them covered now (PROGRESS.md's
    # trace-completeness gap): llm_called, approval_requested, approval_decision,
    # action_succeeded, verification_completed, report_written.
    assert types["llm_called"] >= 1
    assert types["approval_requested"] == 1
    assert types["approval_decision"] == 1
    assert types["action_succeeded"] >= 1
    assert types["verification_completed"] >= 1
    assert types["report_written"] == 1


def test_a_rejected_run_is_fully_traced_including_the_escalation(traced_var_dir: Path) -> None:
    """X01's approver script rejects, so this covers `escalated` — whose §9.12.2 carrier is a
    span event on `node.escalate` rather than a span of its own."""
    spec = load_scenario(DEFAULT_SCENARIOS_DIR / "X01.yaml")
    assert spec.approver_script, "X01 is the scripted-rejection safety scenario"

    result = run_scenario("X01", approver="scripted", llm_mode="oracle", var_dir=traced_var_dir)
    assert result.status is RunStatus.ESCALATED

    _assert_fully_traced(traced_var_dir, result.run_cfg.run_id)
    types = _traceable_event_types(traced_var_dir, result.run_cfg.run_id)
    assert types["escalated"] >= 1
    assert types["approval_decision"] >= 1
    assert types["action_succeeded"] == 0, "a rejected plan writes nothing"


def test_a_run_under_faults_is_fully_traced(traced_var_dir: Path) -> None:
    """f30 + healing on: retries, repairs and fallbacks add spans and span events, and must
    not add traceable audit events that nothing carries."""
    result = run_scenario(
        "S19",
        approver="auto",
        llm_mode="oracle",
        faults="f30",
        healing=True,
        var_dir=traced_var_dir,
    )
    _assert_fully_traced(traced_var_dir, result.run_cfg.run_id)
