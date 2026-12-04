"""Job physics (§9.3.5): a rerun fails while its blocker holds, succeeds once it is fixed."""

from roc.mockenv.registry import call_tool
from roc.mockenv.world import World


def test_rerun_fails_while_blocker_holds_then_succeeds_after_fix(rich_world: World) -> None:
    # settlement_batch is blocked on the nse obligation file, which has not arrived yet.
    result = call_tool(
        rich_world,
        "rerun_job",
        {"job_id": "settlement_batch", "business_date": "2026-12-02"},
        idempotency_key="rerun-1",
    )
    assert result["outcome"] == "FAILED"
    assert rich_world.get_job("settlement_batch")["status"] == "FAILED"

    # advance the clock past the file's 02:15 arrival, then rerun again.
    rich_world.clock.advance(3600)
    result = call_tool(
        rich_world,
        "rerun_job",
        {"job_id": "settlement_batch", "business_date": "2026-12-02"},
        idempotency_key="rerun-2",
    )
    assert result["outcome"] == "SUCCEEDED"
    assert rich_world.get_job("settlement_batch")["status"] == "SUCCESS"


def test_on_success_effect_clears_reconciliation(rich_world: World) -> None:
    assert rich_world.get_reconciliation("2026-12-02")["unsettled_count"] == 100
    rich_world.clock.advance(3600)
    call_tool(
        rich_world,
        "rerun_job",
        {"job_id": "settlement_batch", "business_date": "2026-12-02"},
        idempotency_key="rerun-3",
    )
    assert rich_world.get_reconciliation("2026-12-02")["unsettled_count"] == 0


def test_rerun_already_successful_job_is_a_noop(rich_world: World) -> None:
    rich_world.clock.advance(3600)
    call_tool(
        rich_world,
        "rerun_job",
        {"job_id": "settlement_batch", "business_date": "2026-12-02"},
        idempotency_key="rerun-4",
    )
    result = call_tool(
        rich_world,
        "rerun_job",
        {"job_id": "settlement_batch", "business_date": "2026-12-02"},
        idempotency_key="rerun-5",
    )
    assert result["outcome"] == "ALREADY_SUCCEEDED"


def test_trigger_job_only_succeeds_from_not_run(rich_world: World) -> None:
    result = call_tool(
        rich_world,
        "trigger_job",
        {"job_id": "settlement_batch", "business_date": "2026-12-02"},
        idempotency_key="trigger-1",
    )
    assert result["outcome"] == "INVALID_STATE"
