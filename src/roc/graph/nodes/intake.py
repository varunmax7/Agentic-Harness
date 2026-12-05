"""`intake` (implementation.md §9.7.3 node contract table).

Reads: ``alert``. Writes: identity (``run_id``/``thread_id``/``incident_id``/``scenario_id``,
copied from ``deps.run_cfg`` so state is self-contained for checkpointing), ``status``,
``budget``, ``prompt_versions``. External effects: an ``incidents`` row (``INSERT OR IGNORE``)
and an ``alert_received`` audit event. On error (an alert that fails `Alert` validation):
`roc/graph/routing.py`'s `after_intake` routes straight to `fail`, not `escalate`.
"""

from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from roc.domain.alert import Alert
from roc.domain.ids import new_event_id
from roc.graph.deps import HarnessDeps
from roc.graph.state import IncidentState
from roc.harness import audit
from roc.harness.context import RunCtx
from roc.harness.errors import InvalidAlert


def intake(state: IncidentState, deps: HarnessDeps) -> dict[str, Any]:
    try:
        alert = Alert.model_validate(state["alert"])
    except (ValidationError, KeyError) as exc:
        raise InvalidAlert(str(exc)) from exc

    run_cfg = deps.run_cfg
    ctx = RunCtx(
        run_id=run_cfg.run_id,
        thread_id=run_cfg.thread_id,
        incident_id=run_cfg.incident_id,
        plan_id="",
        approval_id="",
        runbook_id="",
    )

    deps.conn.execute(
        "INSERT OR IGNORE INTO incidents (incident_id, thread_id, scenario_id, status, opened_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            run_cfg.incident_id,
            run_cfg.thread_id,
            run_cfg.scenario_id,
            "OPEN",
            datetime.now(UTC).isoformat(),
        ),
    )
    deps.conn.commit()

    audit.emit(
        deps.conn,
        "alert_received",
        {"alert": alert.model_dump(mode="json")},
        "system",
        ctx,
        event_id=new_event_id("alert_received", run_cfg.incident_id),
    )

    return {
        "run_id": run_cfg.run_id,
        "thread_id": run_cfg.thread_id,
        "incident_id": run_cfg.incident_id,
        "scenario_id": run_cfg.scenario_id,
        "alert": alert.model_dump(mode="json"),
        "budget": {
            "llm_calls": 0,
            "tool_calls": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "cost_usd": 0.0,
        },
        "prompt_versions": {},
    }
