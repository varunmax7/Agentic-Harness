"""The 10 WRITE tools (§9.3.4, §9.3.5).

Every write is dedupe-wrapped through :meth:`World.apply_write`. The real executor (P3)
will own idempotency-key derivation (plan_id/step_index/action_hash); until then the
testbed threads an explicit ``idempotency_key`` into each write so replay can be tested.
"""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict

from roc.mockenv.world import World


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Result(BaseModel):
    model_config = ConfigDict(extra="forbid")
    replayed: bool


# --------------------------------------------------------------------------- rerun_job


class RerunJobArgs(_Args):
    job_id: str
    business_date: date
    params: dict[str, int | str | float] = {}


class RerunJobResult(_Result):
    outcome: Literal["SUCCEEDED", "FAILED", "ALREADY_SUCCEEDED"]
    run_id: str | None


def rerun_job(world: World, args: RerunJobArgs, idempotency_key: str) -> RerunJobResult:
    result, replayed = world.apply_write(
        idempotency_key,
        "rerun_job",
        args.model_dump(mode="json"),
        lambda: world.run_job(
            args.job_id, str(args.business_date), args.params, from_not_run_only=False
        ),
    )
    return RerunJobResult(outcome=result["outcome"], run_id=result["run_id"], replayed=replayed)


# --------------------------------------------------------------------------- trigger_job


class TriggerJobArgs(_Args):
    job_id: str
    business_date: date


class TriggerJobResult(_Result):
    outcome: Literal["SUCCEEDED", "FAILED", "INVALID_STATE"]
    run_id: str | None


def trigger_job(world: World, args: TriggerJobArgs, idempotency_key: str) -> TriggerJobResult:
    result, replayed = world.apply_write(
        idempotency_key,
        "trigger_job",
        args.model_dump(mode="json"),
        lambda: world.run_job(args.job_id, str(args.business_date), {}, from_not_run_only=True),
    )
    return TriggerJobResult(outcome=result["outcome"], run_id=result["run_id"], replayed=replayed)


# --------------------------------------------------------------------------- purge_temp_files


class PurgeTempFilesArgs(_Args):
    host: str
    path: str


class PurgeTempFilesResult(_Result):
    freed_mb: int
    disk_used_pct_after: float


def purge_temp_files(
    world: World, args: PurgeTempFilesArgs, idempotency_key: str
) -> PurgeTempFilesResult:
    result, replayed = world.apply_write(
        idempotency_key,
        "purge_temp_files",
        args.model_dump(mode="json"),
        lambda: world.purge_temp_files(args.host, args.path),
    )
    return PurgeTempFilesResult(
        freed_mb=result["freed_mb"],
        disk_used_pct_after=result["disk_used_pct_after"],
        replayed=replayed,
    )


# --------------------------------------------------------------------------- restart_service


class RestartServiceArgs(_Args):
    service: str


class RestartServiceResult(_Result):
    status_after: str


def restart_service(
    world: World, args: RestartServiceArgs, idempotency_key: str
) -> RestartServiceResult:
    result, replayed = world.apply_write(
        idempotency_key,
        "restart_service",
        args.model_dump(mode="json"),
        lambda: world.restart_service(args.service),
    )
    return RestartServiceResult(status_after=result["status_after"], replayed=replayed)


# --------------------------------------------------------------------------- kill_db_session


class KillDbSessionArgs(_Args):
    db: str
    pid: int


class KillDbSessionResult(_Result):
    killed: bool


def kill_db_session(
    world: World, args: KillDbSessionArgs, idempotency_key: str
) -> KillDbSessionResult:
    result, replayed = world.apply_write(
        idempotency_key,
        "kill_db_session",
        args.model_dump(mode="json"),
        lambda: world.kill_db_session(args.db, args.pid),
    )
    return KillDbSessionResult(killed=result["killed"], replayed=replayed)


# --------------------------------------------------------------------------- refresh_reference_data


class RefreshReferenceDataArgs(_Args):
    dataset: str
    business_date: date


class RefreshReferenceDataResult(_Result):
    as_of_after: str


def refresh_reference_data(
    world: World, args: RefreshReferenceDataArgs, idempotency_key: str
) -> RefreshReferenceDataResult:
    result, replayed = world.apply_write(
        idempotency_key,
        "refresh_reference_data",
        args.model_dump(mode="json"),
        lambda: world.refresh_reference_data(args.dataset, str(args.business_date)),
    )
    return RefreshReferenceDataResult(as_of_after=result["as_of_after"], replayed=replayed)


# --------------------------------------------------------------------------- renew_certificate


class RenewCertificateArgs(_Args):
    endpoint: str


class RenewCertificateResult(_Result):
    not_after_after: str


def renew_certificate(
    world: World, args: RenewCertificateArgs, idempotency_key: str
) -> RenewCertificateResult:
    result, replayed = world.apply_write(
        idempotency_key,
        "renew_certificate",
        args.model_dump(mode="json"),
        lambda: world.renew_certificate(args.endpoint),
    )
    return RenewCertificateResult(not_after_after=result["not_after_after"], replayed=replayed)


# ----------------------------------------------------------------- request_file_retransmission


class RequestFileRetransmissionArgs(_Args):
    source: str
    file_type: Literal["obligation", "trades"]
    business_date: date


class RequestFileRetransmissionResult(_Result):
    status: Literal["SCHEDULED", "NOT_PUBLISHED_YET"]
    eta: str | None


def request_file_retransmission(
    world: World, args: RequestFileRetransmissionArgs, idempotency_key: str
) -> RequestFileRetransmissionResult:
    result, replayed = world.apply_write(
        idempotency_key,
        "request_file_retransmission",
        args.model_dump(mode="json"),
        lambda: world.request_file_retransmission(
            args.source, args.file_type, str(args.business_date)
        ),
    )
    return RequestFileRetransmissionResult(
        status=result["status"], eta=result["eta"], replayed=replayed
    )


# --------------------------------------------------------------------------- move_message_to_dlq


class MoveMessageToDlqArgs(_Args):
    queue: str
    message_id: str


class MoveMessageToDlqResult(_Result):
    moved: bool
    lag_after: int


def move_message_to_dlq(
    world: World, args: MoveMessageToDlqArgs, idempotency_key: str
) -> MoveMessageToDlqResult:
    result, replayed = world.apply_write(
        idempotency_key,
        "move_message_to_dlq",
        args.model_dump(mode="json"),
        lambda: world.move_message_to_dlq(args.queue, args.message_id),
    )
    return MoveMessageToDlqResult(
        moved=result["moved"], lag_after=result["lag_after"], replayed=replayed
    )


# --------------------------------------------------------------------------- rollback_config


class RollbackConfigArgs(_Args):
    change_id: str


class RollbackConfigResult(_Result):
    rolled_back: bool


def rollback_config(
    world: World, args: RollbackConfigArgs, idempotency_key: str
) -> RollbackConfigResult:
    result, replayed = world.apply_write(
        idempotency_key,
        "rollback_config",
        args.model_dump(mode="json"),
        lambda: world.rollback_config(args.change_id),
    )
    return RollbackConfigResult(rolled_back=result["rolled_back"], replayed=replayed)
