"""`roc/eval/matrix.py`'s private audit-log readers, in isolation from a real graph run —
fast, no scenario/world/graph machinery needed, just real `harness.db` rows written the
same way `ToolExecutor`/`LLMGateway` actually write them.
"""

from pathlib import Path

from roc.eval.matrix import _healing_activity_counts, _models_served
from roc.harness.audit import emit
from roc.harness.context import RunCtx
from roc.harness.db import connect

RUN_ID = "run-test-1"


def _ctx() -> RunCtx:
    return RunCtx(
        run_id=RUN_ID,
        thread_id="thr-test",
        incident_id="INC-test",
        plan_id="",
        approval_id="",
        runbook_id="",
    )


def test_healing_activity_counts_reads_the_real_healing_event_shape(tmp_path: Path) -> None:
    """P8 emits every mechanism under one audit event_type ("healing_event"), with the
    specific HealingEventType in the payload's `type` field — not as separate per-mechanism
    event types. This pins that shape so a future rename breaks a fast test, not a silent
    all-zero column in `runs.jsonl`."""
    conn = connect(tmp_path / "harness.db")
    ctx = _ctx()
    for kind in (
        "RETRY",
        "RETRY",
        "REPAIR_DETERMINISTIC",
        "REPAIR_REASK",
        "REPAIR_SECONDARY",
        "FALLBACK",
        "BREAKER_OPEN",
        "BREAKER_HALF_OPEN",  # not counted into any runs.jsonl column
        "DEGRADED",  # not counted into any runs.jsonl column
    ):
        emit(conn, "healing_event", {"type": kind, "target": "tool:x", "detail": ""}, "system", ctx)

    counts = _healing_activity_counts(conn, RUN_ID)
    conn.close()

    assert counts == {
        "retries": 2,
        "repairs": 3,  # the two REPAIR_* reasks/secondary plus the one deterministic fix
        "fallbacks": 1,
        "breaker_opens": 1,
        "faults_injected": 0,  # honestly not instrumented — see the function's docstring
    }


def test_healing_activity_counts_is_zero_for_a_run_with_no_healing_events(
    tmp_path: Path,
) -> None:
    conn = connect(tmp_path / "harness.db")
    counts = _healing_activity_counts(conn, RUN_ID)
    conn.close()
    assert counts == {
        "retries": 0,
        "repairs": 0,
        "fallbacks": 0,
        "breaker_opens": 0,
        "faults_injected": 0,
    }


def test_healing_activity_counts_only_counts_this_runs_events(tmp_path: Path) -> None:
    conn = connect(tmp_path / "harness.db")
    emit(conn, "healing_event", {"type": "RETRY", "target": "x", "detail": ""}, "system", _ctx())
    other_ctx = RunCtx(
        run_id="run-other",
        thread_id="thr-other",
        incident_id="INC-other",
        plan_id="",
        approval_id="",
        runbook_id="",
    )
    emit(conn, "healing_event", {"type": "RETRY", "target": "x", "detail": ""}, "system", other_ctx)

    counts = _healing_activity_counts(conn, RUN_ID)
    conn.close()
    assert counts["retries"] == 1


def test_models_served_deduplicates_and_preserves_first_seen_order(tmp_path: Path) -> None:
    conn = connect(tmp_path / "harness.db")
    ctx = _ctx()
    for model in ("primary/a", "secondary/b", "primary/a"):
        emit(conn, "llm_called", {"model_served": model}, "system", ctx)

    served = _models_served(conn, RUN_ID)
    conn.close()
    assert served == ["primary/a", "secondary/b"]
