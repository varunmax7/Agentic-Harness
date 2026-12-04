"""The condition DSL shared by job blockers, runbook verification and grading (§9.3.3).

Conditions are small dicts with a ``type`` discriminator; they are evaluated against a
:class:`~roc.mockenv.world.World` (never against agent claims — that is the whole point).
"""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from roc.mockenv.world import World

CONDITION_TYPES = frozenset(
    {
        "file_present",
        "file_valid",
        "disk_below",
        "service_healthy",
        "pool_capacity_at_least",
        "no_blocking_sessions",
        "job_status",
        "ref_fresh",
        "cert_valid",
        "message_absent",
        "change_rolled_back",
        "param_max",
        "recon_clean",
    }
)


class ConditionError(Exception):
    """Raised for a malformed condition dict (unknown type or missing field)."""


def _require(cond: dict[str, Any], *fields: str) -> None:
    missing = [f for f in fields if f not in cond]
    if missing:
        raise ConditionError(f"condition {cond.get('type')!r} missing field(s): {missing}")


def evaluate_condition(
    world: "World", cond: dict[str, Any], *, params: dict[str, Any] | None = None
) -> bool:
    """Evaluate one condition dict against current world state (§9.3.3)."""
    ctype = cond.get("type")
    if ctype not in CONDITION_TYPES:
        raise ConditionError(f"unknown condition type: {ctype!r}")

    if ctype == "file_present":
        _require(cond, "source", "file_type", "business_date")
        f = world.get_file(cond["source"], cond["file_type"], cond["business_date"])
        if f is None or f["arrives_at"] is None:
            return False
        return world.clock.now() >= world.parse_ts(f["arrives_at"])

    if ctype == "file_valid":
        if not evaluate_condition(world, {**cond, "type": "file_present"}, params=params):
            return False
        f = world.get_file(cond["source"], cond["file_type"], cond["business_date"])
        return bool(f and f["checksum_ok"])

    if ctype == "disk_below":
        _require(cond, "host", "pct")
        latest = world.get_latest_metric(cond["host"], "disk_used_pct")
        return latest is not None and latest < cond["pct"]

    if ctype == "service_healthy":
        _require(cond, "service")
        svc = world.get_service(cond["service"])
        return bool(svc and svc["status"] == "healthy" and svc["pool_in_use"] < svc["pool_max"])

    if ctype == "pool_capacity_at_least":
        _require(cond, "service", "n")
        svc = world.get_service(cond["service"])
        return bool(svc and svc["pool_max"] >= cond["n"])

    if ctype == "no_blocking_sessions":
        _require(cond, "db")
        return not any(s["blocking"] for s in world.list_db_sessions(cond["db"]))

    if ctype == "job_status":
        _require(cond, "job_id", "status")
        job = world.get_job(cond["job_id"])
        return bool(job and job["status"] == cond["status"])

    if ctype == "ref_fresh":
        _require(cond, "dataset", "business_date")
        ref = world.get_reference_data(cond["dataset"])
        return bool(ref and str(ref["as_of"]) >= str(cond["business_date"]))

    if ctype == "cert_valid":
        _require(cond, "endpoint")
        cert = world.get_certificate(cond["endpoint"])
        return bool(cert and world.parse_ts(cert["not_after"]) > world.clock.now())

    if ctype == "message_absent":
        _require(cond, "queue", "message_id")
        q = world.get_queue(cond["queue"])
        return bool(q is None or q["head_message_id"] != cond["message_id"])

    if ctype == "change_rolled_back":
        _require(cond, "change_id")
        change = world.get_change(cond["change_id"])
        return bool(change and change["rolled_back"])

    if ctype == "param_max":
        _require(cond, "param", "max")
        value = (params or {}).get(cond["param"])
        return value is not None and value <= cond["max"]

    if ctype == "recon_clean":
        _require(cond, "business_date")
        recon = world.get_reconciliation(cond["business_date"])
        return bool(recon and recon["unsettled_count"] == 0)

    raise ConditionError(f"unhandled condition type: {ctype!r}")  # pragma: no cover
