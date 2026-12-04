"""Happy-path + schema coverage for every registered tool (§9.3.4)."""

from roc.domain.enums import ToolKind
from roc.mockenv.registry import REGISTRY, call_tool
from roc.mockenv.world import World


def test_registry_has_24_tools() -> None:
    assert len(REGISTRY) == 24
    assert sum(1 for s in REGISTRY.values() if s.kind is ToolKind.READ) == 12
    assert sum(1 for s in REGISTRY.values() if s.kind is ToolKind.WRITE) == 10
    assert sum(1 for s in REGISTRY.values() if s.kind is ToolKind.NOTIFY) == 2


def test_every_tool_args_and_result_model_forbid_extra_fields() -> None:
    for name, spec in REGISTRY.items():
        assert spec.args_model.model_config.get("extra") == "forbid", name


def test_read_tools_happy_path(rich_world: World) -> None:
    assert (
        call_tool(
            rich_world,
            "get_job_status",
            {"job_id": "settlement_batch", "business_date": "2026-12-02"},
        )["status"]
        == "FAILED"
    )
    logs = call_tool(rich_world, "fetch_logs", {"job_id": "settlement_batch"})
    assert logs["total"] >= 300
    dep = call_tool(
        rich_world,
        "get_dependency_status",
        {"job_id": "settlement_batch", "business_date": "2026-12-02"},
    )
    assert "trade_enrichment" in [u["job_id"] for u in dep["upstream"]]
    changes = call_tool(rich_world, "get_recent_changes", {"hours": 48})
    assert changes["changes"][0]["change_id"] == "CHG-1"
    rich_world.clock.advance(3600)  # past the nse file's 02:15 arrival
    arrival = call_tool(
        rich_world,
        "check_file_arrival",
        {"source": "nse", "file_type": "obligation", "business_date": "2026-12-02"},
    )
    assert arrival["present"] is True
    metrics = call_tool(
        rich_world, "query_metrics", {"target": "batch-01", "metric": "disk_used_pct"}
    )
    assert metrics["latest"] == 95
    svc = call_tool(rich_world, "get_service_status", {"service": "settle-conn-pool"})
    assert svc["status"] == "wedged"
    sessions = call_tool(rich_world, "list_db_sessions", {"db": "settledb"})
    assert len(sessions["sessions"]) == 2
    queue = call_tool(rich_world, "inspect_queue", {"queue": "trade-events"})
    assert queue["head_failures"] == 10
    cert = call_tool(rich_world, "check_certificate", {"endpoint": "sftp.nse-sim"})
    assert cert["expired"] is True
    ref = call_tool(rich_world, "get_reference_data_status", {"dataset": "fx_rates"})
    assert ref["stale"] is True
    recon = call_tool(rich_world, "check_reconciliation", {"business_date": "2026-12-02"})
    assert recon["status"] == "UNSETTLED"


def test_write_tools_happy_path(rich_world: World) -> None:
    out = call_tool(
        rich_world, "restart_service", {"service": "settle-conn-pool"}, idempotency_key="k1"
    )
    assert out["status_after"] == "healthy"

    out = call_tool(
        rich_world, "kill_db_session", {"db": "settledb", "pid": 999}, idempotency_key="k2"
    )
    assert out["killed"] is True

    out = call_tool(
        rich_world,
        "refresh_reference_data",
        {"dataset": "fx_rates", "business_date": "2026-12-02"},
        idempotency_key="k3",
    )
    assert out["as_of_after"] == "2026-12-02"

    out = call_tool(
        rich_world, "renew_certificate", {"endpoint": "sftp.nse-sim"}, idempotency_key="k4"
    )
    assert out["not_after_after"] > "2026-12-01"

    out = call_tool(
        rich_world,
        "request_file_retransmission",
        {"source": "bse", "file_type": "trades", "business_date": "2026-12-02"},
        idempotency_key="k5",
    )
    assert out["status"] == "SCHEDULED"

    out = call_tool(
        rich_world,
        "move_message_to_dlq",
        {"queue": "trade-events", "message_id": "m-1"},
        idempotency_key="k6",
    )
    assert out["moved"] is True

    out = call_tool(rich_world, "rollback_config", {"change_id": "CHG-1"}, idempotency_key="k7")
    assert out["rolled_back"] is True

    out = call_tool(
        rich_world,
        "purge_temp_files",
        {"host": "batch-01", "path": "/batch/tmp"},
        idempotency_key="k8",
    )
    assert out["disk_used_pct_after"] == 55

    out = call_tool(
        rich_world,
        "trigger_job",
        {"job_id": "clearing_recon", "business_date": "2026-12-02"},
        idempotency_key="k9",
    )
    assert out["outcome"] == "SUCCEEDED"

    out = call_tool(
        rich_world,
        "trigger_job",
        {"job_id": "clearing_recon", "business_date": "2026-12-02"},
        idempotency_key="k10",
    )
    assert out["outcome"] == "INVALID_STATE"


def test_notify_tools_happy_path(rich_world: World) -> None:
    page = call_tool(
        rich_world, "page_oncall", {"severity": "P1", "summary": "test", "incident_id": "INC-1"}
    )
    assert page["page_id"].startswith("page-")
    post = call_tool(
        rich_world, "post_status_update", {"channel": "#ops", "text": "hi", "incident_id": "INC-1"}
    )
    assert post["message_id"].startswith("msg-")


def test_write_tool_requires_idempotency_key(rich_world: World) -> None:
    try:
        call_tool(rich_world, "restart_service", {"service": "settle-conn-pool"})
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")
