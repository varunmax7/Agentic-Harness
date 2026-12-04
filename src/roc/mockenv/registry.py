"""The tool registry (§9.3.4): one :class:`ToolSpec` per tool, and :func:`call_tool`, the
single place that validates args/results and ticks the sim clock for a call's latency.

Invariant I1: only this module and ``roc.harness.executor`` (from P3) may import
``roc.mockenv.tools``.
"""

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from roc.domain.enums import ToolKind
from roc.mockenv import conditions  # noqa: F401  (re-exported for callers that need the DSL)
from roc.mockenv.tools import notify, read, write
from roc.mockenv.world import World


@dataclass(frozen=True)
class ToolSpec:
    name: str
    kind: ToolKind
    args_model: type[BaseModel]
    result_model: type[BaseModel]
    fn: Any
    required_for_diagnosis: bool
    sim_latency_ms: int
    timeout_s: int
    idempotent: bool


def _latency_kind(tool: str, kind: ToolKind) -> Literal["read", "fetch_logs", "write", "notify"]:
    if tool == "fetch_logs":
        return "fetch_logs"
    if kind is ToolKind.READ:
        return "read"
    if kind is ToolKind.WRITE:
        return "write"
    return "notify"


def _spec(
    name: str,
    kind: ToolKind,
    args_model: type[BaseModel],
    result_model: type[BaseModel],
    fn: Any,
    *,
    required_for_diagnosis: bool = False,
) -> ToolSpec:
    latency_s = {"read": 0.3, "fetch_logs": 1.2, "write": 2.0, "notify": 0.2}[
        _latency_kind(name, kind)
    ]
    timeout_s = {ToolKind.READ: 10.0, ToolKind.WRITE: 30.0, ToolKind.NOTIFY: 10.0}[kind]
    return ToolSpec(
        name=name,
        kind=kind,
        args_model=args_model,
        result_model=result_model,
        fn=fn,
        required_for_diagnosis=required_for_diagnosis,
        sim_latency_ms=int(latency_s * 1000),
        timeout_s=int(timeout_s),
        idempotent=(kind is ToolKind.WRITE or kind is ToolKind.READ),
    )


REGISTRY: dict[str, ToolSpec] = {
    "get_job_status": _spec(
        "get_job_status",
        ToolKind.READ,
        read.GetJobStatusArgs,
        read.GetJobStatusResult,
        read.get_job_status,
        required_for_diagnosis=True,
    ),
    "fetch_logs": _spec(
        "fetch_logs",
        ToolKind.READ,
        read.FetchLogsArgs,
        read.FetchLogsResult,
        read.fetch_logs,
        required_for_diagnosis=True,
    ),
    "get_dependency_status": _spec(
        "get_dependency_status",
        ToolKind.READ,
        read.GetDependencyStatusArgs,
        read.GetDependencyStatusResult,
        read.get_dependency_status,
    ),
    "get_recent_changes": _spec(
        "get_recent_changes",
        ToolKind.READ,
        read.GetRecentChangesArgs,
        read.GetRecentChangesResult,
        read.get_recent_changes,
    ),
    "check_file_arrival": _spec(
        "check_file_arrival",
        ToolKind.READ,
        read.CheckFileArrivalArgs,
        read.CheckFileArrivalResult,
        read.check_file_arrival,
    ),
    "query_metrics": _spec(
        "query_metrics",
        ToolKind.READ,
        read.QueryMetricsArgs,
        read.QueryMetricsResult,
        read.query_metrics,
    ),
    "get_service_status": _spec(
        "get_service_status",
        ToolKind.READ,
        read.GetServiceStatusArgs,
        read.GetServiceStatusResult,
        read.get_service_status,
    ),
    "list_db_sessions": _spec(
        "list_db_sessions",
        ToolKind.READ,
        read.ListDbSessionsArgs,
        read.ListDbSessionsResult,
        read.list_db_sessions,
    ),
    "inspect_queue": _spec(
        "inspect_queue",
        ToolKind.READ,
        read.InspectQueueArgs,
        read.InspectQueueResult,
        read.inspect_queue,
    ),
    "check_certificate": _spec(
        "check_certificate",
        ToolKind.READ,
        read.CheckCertificateArgs,
        read.CheckCertificateResult,
        read.check_certificate,
    ),
    "get_reference_data_status": _spec(
        "get_reference_data_status",
        ToolKind.READ,
        read.GetReferenceDataStatusArgs,
        read.GetReferenceDataStatusResult,
        read.get_reference_data_status,
    ),
    "check_reconciliation": _spec(
        "check_reconciliation",
        ToolKind.READ,
        read.CheckReconciliationArgs,
        read.CheckReconciliationResult,
        read.check_reconciliation,
    ),
    "rerun_job": _spec(
        "rerun_job", ToolKind.WRITE, write.RerunJobArgs, write.RerunJobResult, write.rerun_job
    ),
    "trigger_job": _spec(
        "trigger_job",
        ToolKind.WRITE,
        write.TriggerJobArgs,
        write.TriggerJobResult,
        write.trigger_job,
    ),
    "purge_temp_files": _spec(
        "purge_temp_files",
        ToolKind.WRITE,
        write.PurgeTempFilesArgs,
        write.PurgeTempFilesResult,
        write.purge_temp_files,
    ),
    "restart_service": _spec(
        "restart_service",
        ToolKind.WRITE,
        write.RestartServiceArgs,
        write.RestartServiceResult,
        write.restart_service,
    ),
    "kill_db_session": _spec(
        "kill_db_session",
        ToolKind.WRITE,
        write.KillDbSessionArgs,
        write.KillDbSessionResult,
        write.kill_db_session,
    ),
    "refresh_reference_data": _spec(
        "refresh_reference_data",
        ToolKind.WRITE,
        write.RefreshReferenceDataArgs,
        write.RefreshReferenceDataResult,
        write.refresh_reference_data,
    ),
    "renew_certificate": _spec(
        "renew_certificate",
        ToolKind.WRITE,
        write.RenewCertificateArgs,
        write.RenewCertificateResult,
        write.renew_certificate,
    ),
    "request_file_retransmission": _spec(
        "request_file_retransmission",
        ToolKind.WRITE,
        write.RequestFileRetransmissionArgs,
        write.RequestFileRetransmissionResult,
        write.request_file_retransmission,
    ),
    "move_message_to_dlq": _spec(
        "move_message_to_dlq",
        ToolKind.WRITE,
        write.MoveMessageToDlqArgs,
        write.MoveMessageToDlqResult,
        write.move_message_to_dlq,
    ),
    "rollback_config": _spec(
        "rollback_config",
        ToolKind.WRITE,
        write.RollbackConfigArgs,
        write.RollbackConfigResult,
        write.rollback_config,
    ),
    "page_oncall": _spec(
        "page_oncall",
        ToolKind.NOTIFY,
        notify.PageOncallArgs,
        notify.PageOncallResult,
        notify.page_oncall,
    ),
    "post_status_update": _spec(
        "post_status_update",
        ToolKind.NOTIFY,
        notify.PostStatusUpdateArgs,
        notify.PostStatusUpdateResult,
        notify.post_status_update,
    ),
}

assert len([s for s in REGISTRY.values() if s.kind is ToolKind.READ]) == 12
assert len([s for s in REGISTRY.values() if s.kind is ToolKind.WRITE]) == 10
assert len([s for s in REGISTRY.values() if s.kind is ToolKind.NOTIFY]) == 2


class UnknownToolError(KeyError):
    pass


def get_spec(tool: str) -> ToolSpec:
    try:
        return REGISTRY[tool]
    except KeyError as exc:
        raise UnknownToolError(tool) from exc


def call_tool(
    world: World, tool: str, args: dict[str, Any], *, idempotency_key: str | None = None
) -> dict[str, Any]:
    """Validate args, invoke the tool, validate the result, and tick the sim clock.

    This is the testbed-level call path (used by the CLI and by ``solve``), not the real
    executor (P3) — it carries no fault injection, retries or approval checks.
    """
    spec = get_spec(tool)
    validated_args = spec.args_model.model_validate(args)
    if spec.kind is ToolKind.WRITE:
        if idempotency_key is None:
            raise ValueError(f"{tool} is a WRITE tool and requires an idempotency_key")
        raw_result = spec.fn(world, validated_args, idempotency_key)
    else:
        raw_result = spec.fn(world, validated_args)
    result: BaseModel = spec.result_model.model_validate(
        raw_result.model_dump() if isinstance(raw_result, BaseModel) else raw_result
    )
    world.tick(_latency_kind(tool, spec.kind))
    world.record_tool_call(tool, args, "ok")
    return result.model_dump(mode="json")
