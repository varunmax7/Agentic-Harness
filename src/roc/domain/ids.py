"""Canonical JSON and the harness's deterministic ID scheme (implementation.md §9.8.1).

No other module may hand-roll hashes or IDs — go through this module.
"""

import hashlib
import json
from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4


def canonical_json(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def sha256_hex(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def new_run_id(utc: datetime | None = None) -> str:
    utc = utc or datetime.now(UTC)
    return f"run-{utc:%Y%m%d%H%M%S}-{uuid4().hex[:6]}"


def new_incident_id(business_date: date, scenario_id: str, run_id: str) -> str:
    return f"INC-{business_date:%Y%m%d}-{scenario_id}-{run_id[-6:]}"


def new_thread_id(incident_id: str) -> str:
    return f"thr-{incident_id}"


def new_plan_id(incident_id: str, plan_attempt: int) -> str:
    return f"{incident_id}-P{plan_attempt}"


def new_approval_id(plan_id: str) -> str:
    return f"APR-{plan_id}"


def compute_action_hash(
    incident_id: str, plan_id: str, step_index: int, tool: str, args: dict[str, Any]
) -> str:
    payload = {
        "incident_id": incident_id,
        "plan_id": plan_id,
        "step_index": step_index,
        "tool": tool,
        "args": args,
    }
    return sha256_hex(canonical_json(payload))


def compute_idempotency_key(plan_id: str, step_index: int, action_hash: str) -> str:
    return f"idem-{plan_id}-{step_index}-{action_hash[:16]}"


def new_event_id(event_type: str, natural_key: str | None = None) -> str:
    """Deterministic for side-effect events (e.g. ``approval_requested:APR-…``), else random."""
    if natural_key is not None:
        return f"{event_type}:{natural_key}"
    return uuid4().hex
