from typing import Any

import pytest

from roc.graph.observe import expand_verification, interpret, observe, read_for
from roc.harness.errors import ConditionNotObservable

# One case per §9.3.3 row: (condition, read tool, a satisfying result, a failing result)
CASES: list[tuple[dict[str, Any], str, dict[str, Any], dict[str, Any]]] = [
    (
        {
            "type": "file_present",
            "source": "nse",
            "file_type": "obligation",
            "business_date": "2026-12-02",
        },
        "check_file_arrival",
        {"present": True},
        {"present": False},
    ),
    (
        {
            "type": "file_valid",
            "source": "nse",
            "file_type": "obligation",
            "business_date": "2026-12-02",
        },
        "check_file_arrival",
        {"present": True, "checksum_ok": True},
        {"present": True, "checksum_ok": False},
    ),
    (
        {"type": "disk_below", "host": "batch-01", "pct": 80},
        "query_metrics",
        {"latest": 55.0},
        {"latest": 98.0},
    ),
    (
        {"type": "service_healthy", "service": "settledb"},
        "get_service_status",
        {"status": "healthy", "pool_in_use": 1, "pool_max": 50},
        {"status": "degraded", "pool_in_use": 50, "pool_max": 50},
    ),
    (
        {"type": "pool_capacity_at_least", "service": "settledb", "n": 50},
        "get_service_status",
        {"status": "healthy", "pool_in_use": 0, "pool_max": 50},
        {"status": "healthy", "pool_in_use": 0, "pool_max": 5},
    ),
    (
        {"type": "no_blocking_sessions", "db": "settledb"},
        "list_db_sessions",
        {"sessions": [{"blocking": False}]},
        {"sessions": [{"blocking": True}]},
    ),
    (
        {
            "type": "job_status",
            "job_id": "settlement_batch",
            "business_date": "2026-12-02",
            "status": "SUCCESS",
        },
        "get_job_status",
        {"status": "SUCCESS"},
        {"status": "FAILED"},
    ),
    (
        {"type": "ref_fresh", "dataset": "fx_rates", "business_date": "2026-12-02"},
        "get_reference_data_status",
        {"as_of": "2026-12-02"},
        {"as_of": "2026-12-01"},
    ),
    (
        {"type": "cert_valid", "endpoint": "upload.nse"},
        "check_certificate",
        {"expired": False},
        {"expired": True},
    ),
    (
        {"type": "message_absent", "queue": "trades.in", "message_id": "m-1"},
        "inspect_queue",
        {"head_message_id": "m-2"},
        {"head_message_id": "m-1"},
    ),
    (
        {"type": "change_rolled_back", "change_id": "CHG-1"},
        "get_recent_changes",
        {"changes": [{"change_id": "CHG-1", "rolled_back": True}]},
        {"changes": [{"change_id": "CHG-1", "rolled_back": False}]},
    ),
    (
        {
            "type": "param_max",
            "param": "chunk_size",
            "max": 10000,
            "job_id": "j",
            "business_date": "2026-12-02",
        },
        "get_job_status",
        {"params": {"chunk_size": 5000}},
        {"params": {"chunk_size": 50000}},
    ),
    (
        {"type": "recon_clean", "business_date": "2026-12-02"},
        "check_reconciliation",
        {"unsettled_count": 0},
        {"unsettled_count": 1240},
    ),
]


@pytest.mark.parametrize(("cond", "tool", "good", "bad"), CASES, ids=[c[0]["type"] for c in CASES])
def test_every_condition_maps_to_a_read_tool_and_interprets_both_ways(
    cond: dict[str, Any], tool: str, good: dict[str, Any], bad: dict[str, Any]
) -> None:
    observed_tool, args = read_for(cond)
    assert observed_tool == tool
    assert isinstance(args, dict)
    assert interpret(cond, good) is True
    assert interpret(cond, bad) is False


def test_read_for_rejects_an_unknown_condition_type() -> None:
    with pytest.raises(ConditionNotObservable):
        read_for({"type": "not_a_condition"})


def test_read_for_rejects_a_condition_missing_a_field() -> None:
    with pytest.raises(ConditionNotObservable):
        read_for({"type": "disk_below"})  # no host


def test_interpret_rejects_an_unknown_condition_type() -> None:
    with pytest.raises(ConditionNotObservable):
        interpret({"type": "not_a_condition"}, {})


class _FakeExecutor:
    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call_read(self, tool: str, args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        self.calls.append((tool, args))
        return self.result


def test_observe_calls_the_read_tool_and_returns_the_verdict() -> None:
    executor = _FakeExecutor({"status": "SUCCESS"})
    cond = {
        "type": "job_status",
        "job_id": "settlement_batch",
        "business_date": "2026-12-02",
        "status": "SUCCESS",
    }
    passed, tool, args, observed = observe(executor, None, cond)  # type: ignore[arg-type]
    assert passed is True
    assert tool == "get_job_status"
    assert args == {"job_id": "settlement_batch", "business_date": "2026-12-02"}
    assert observed == {"status": "SUCCESS"}
    assert executor.calls == [("get_job_status", args)]


# ----------------------------------------------------------------- verification expansion

ALERT = {"job_id": "settlement_batch", "business_date": "2026-12-02"}
PLAN = {"steps": [{"args": {"host": "batch-01"}}]}


def test_expand_renders_placeholders_from_alert_and_plan() -> None:
    templates = [
        {
            "type": "job_status",
            "job_id": "{{ alert.job_id }}",
            "business_date": "{{ alert.business_date }}",
            "status": "SUCCESS",
        },
        {"type": "disk_below", "host": "{{ plan.steps[0].args.host }}", "pct": 80},
    ]
    expanded = expand_verification(
        templates, alert=ALERT, plan=PLAN, diagnosis={}, executed_actions=[]
    )
    assert expanded[0]["job_id"] == "settlement_batch"
    assert expanded[0]["status"] == "SUCCESS"
    assert expanded[1]["host"] == "batch-01"
    assert expanded[1]["pct"] == 80  # non-strings pass through untouched


def test_expand_drops_a_template_whose_when_does_not_hold() -> None:
    templates = [
        {
            "type": "recon_clean",
            "business_date": "{{ alert.business_date }}",
            "when": "alert.job_id == 'settlement_batch'",
        },
        {
            "type": "recon_clean",
            "business_date": "{{ alert.business_date }}",
            "when": "alert.job_id == 'something_else'",
        },
    ]
    expanded = expand_verification(
        templates, alert=ALERT, plan=PLAN, diagnosis={}, executed_actions=[]
    )
    assert len(expanded) == 1
    assert "when" not in expanded[0]


def test_expand_repeats_a_template_per_matching_executed_action() -> None:
    templates = [
        {
            "type": "job_status",
            "job_id": "{{ action.args.job_id }}",
            "business_date": "{{ alert.business_date }}",
            "status": "SUCCESS",
            "for_each_action": "rerun_job",
        }
    ]
    actions = [
        {"tool": "rerun_job", "args": {"job_id": "upstream"}},
        {"tool": "purge_temp_files", "args": {"host": "batch-01"}},
        {"tool": "rerun_job", "args": {"job_id": "settlement_batch"}},
    ]
    expanded = expand_verification(
        templates, alert=ALERT, plan=PLAN, diagnosis={}, executed_actions=actions
    )
    assert [c["job_id"] for c in expanded] == ["upstream", "settlement_batch"]
    assert all("for_each_action" not in c for c in expanded)


def test_expand_yields_nothing_when_no_action_matches_for_each() -> None:
    templates = [
        {"type": "job_status", "job_id": "{{ action.args.job_id }}", "for_each_action": "rerun_job"}
    ]
    assert (
        expand_verification(templates, alert=ALERT, plan=PLAN, diagnosis={}, executed_actions=[])
        == []
    )
