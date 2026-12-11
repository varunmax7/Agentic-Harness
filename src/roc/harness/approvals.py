"""Approvals store (implementation.md §9.8.3): the approvals table is the source of truth (I9).

`build_request` is a pure function; everything else talks to harness.db.

Both side-effecting methods run inside their §9.12.2 span (`approval.request`,
`approval.decision`), carrying the `roc.event_id` of the audit event they emit — which is what
makes an approval traceable end to end (§9.12.4, I11).
"""

import json
import sqlite3
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Literal

from roc.domain.approval import ApprovalAction, ApprovalDecision, ApprovalRequest
from roc.domain.ids import (
    canonical_json,
    compute_action_hash,
    compute_idempotency_key,
    new_approval_id,
)
from roc.domain.plan import RemediationPlan
from roc.harness import audit, telemetry
from roc.harness.audit import AuditCtx
from roc.harness.db import begin_immediate
from roc.harness.errors import ApprovalNotFound

RiskFn = Callable[[str, dict[str, Any]], Literal["low", "medium", "high"]]


def _default_risk(tool: str, args: dict[str, Any]) -> Literal["low", "medium", "high"]:
    """Placeholder until the runbook's own risk classification lands (P2.5/P6)."""
    return "medium"


def build_request(
    state: Mapping[str, Any],
    plan: RemediationPlan,
    requested_at: datetime | None = None,
    risk_fn: RiskFn = _default_risk,
) -> ApprovalRequest:
    """Build the approval request for a plan. Pure: no I/O, same inputs → same output."""
    incident_id = state["incident_id"]
    thread_id = state["thread_id"]
    actions = []
    checks = []
    for step in plan.steps:
        if step.kind == "action":
            action_hash = compute_action_hash(
                incident_id, plan.plan_id, step.index, step.tool, step.args
            )
            idempotency_key = compute_idempotency_key(plan.plan_id, step.index, action_hash)
            actions.append(
                ApprovalAction(
                    step_index=step.index,
                    tool=step.tool,
                    args=step.args,
                    risk=risk_fn(step.tool, step.args),
                    action_hash=action_hash,
                    idempotency_key=idempotency_key,
                )
            )
        else:
            checks.append(step)
    return ApprovalRequest(
        approval_id=new_approval_id(plan.plan_id),
        incident_id=incident_id,
        thread_id=thread_id,
        plan_id=plan.plan_id,
        runbook_id=plan.runbook_id,
        diagnosis_summary=state.get("diagnosis_summary", ""),
        actions=actions,
        checks=checks,
        evidence_refs=list(state.get("evidence_refs", [])),
        rollback=plan.rollback,
        requested_at=requested_at or datetime.now(UTC),
    )


class ApprovalsStore:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def ensure_requested(self, req: ApprovalRequest, ctx: AuditCtx) -> None:
        """INSERT OR IGNORE the request row, then emit its (deterministic) audit event.

        Safe to call every time the approval_gate node re-runs (I4/I9): a second call is a no-op.
        """
        action_hashes = [action.action_hash for action in req.actions]
        event_id = f"approval_requested:{req.approval_id}"
        with telemetry.span(
            "approval.request",
            **{
                "roc.event_id": event_id,
                "roc.approval_id": req.approval_id,
                "roc.plan_id": req.plan_id,
                "roc.actions": len(req.actions),
            },
        ):
            with begin_immediate(self.conn):
                self.conn.execute(
                    "INSERT OR IGNORE INTO approvals "
                    "(approval_id, thread_id, incident_id, plan_id, action_hashes_json, "
                    "request_json, status, requested_at) VALUES (?,?,?,?,?,?,?,?)",
                    (
                        req.approval_id,
                        req.thread_id,
                        req.incident_id,
                        req.plan_id,
                        canonical_json(action_hashes),
                        req.model_dump_json(),
                        "pending",
                        req.requested_at.isoformat(),
                    ),
                )
            audit.emit(
                self.conn,
                "approval_requested",
                req.model_dump(mode="json"),
                "agent",
                ctx,
                event_id=event_id,
            )

    def get_decision(self, approval_id: str) -> ApprovalDecision | None:
        """None while pending; the recorded decision once approved or rejected."""
        row = self.conn.execute(
            "SELECT status, approver, comment, decided_at FROM approvals WHERE approval_id = ?",
            (approval_id,),
        ).fetchone()
        if row is None or row["status"] == "pending":
            return None
        return ApprovalDecision(
            approval_id=approval_id,
            decision=row["status"],
            approver=row["approver"],
            comment=row["comment"],
            decided_at=datetime.fromisoformat(row["decided_at"]),
        )

    def record_decision(self, decision: ApprovalDecision, ctx: AuditCtx) -> ApprovalDecision:
        """Transition pending → decided exactly once (I9); a later call returns the first one."""
        event_id = f"approval_decision:{decision.approval_id}"
        with telemetry.span(
            "approval.decision",
            **{"roc.event_id": event_id, "roc.approval_id": decision.approval_id},
        ):
            with begin_immediate(self.conn):
                row = self.conn.execute(
                    "SELECT status, approver, comment, decided_at FROM approvals "
                    "WHERE approval_id = ?",
                    (decision.approval_id,),
                ).fetchone()
                if row is None:
                    raise ApprovalNotFound(decision.approval_id)
                if row["status"] != "pending":
                    # Already decided — by `roc approve` before this resume, or by this very
                    # call in a process that died before returning. The span still carries the
                    # event_id of the decision this records, because that is the event it is
                    # the trace of; nothing new is emitted (I9).
                    telemetry.annotate(
                        **{
                            "roc.decision": row["status"],
                            "roc.approver": row["approver"],
                            "roc.replayed": True,
                        }
                    )
                    return ApprovalDecision(
                        approval_id=decision.approval_id,
                        decision=row["status"],
                        approver=row["approver"],
                        comment=row["comment"],
                        decided_at=datetime.fromisoformat(row["decided_at"]),
                    )
                self.conn.execute(
                    "UPDATE approvals SET status = ?, decided_at = ?, approver = ?, comment = ? "
                    "WHERE approval_id = ? AND status = 'pending'",
                    (
                        decision.decision,
                        decision.decided_at.isoformat(),
                        decision.approver,
                        decision.comment,
                        decision.approval_id,
                    ),
                )
            telemetry.annotate(
                **{
                    "roc.decision": decision.decision,
                    "roc.approver": decision.approver,
                    "roc.replayed": False,
                }
            )
            audit.emit(
                self.conn,
                "approval_decision",
                decision.model_dump(mode="json"),
                f"human:{decision.approver}",
                ctx,
                event_id=event_id,
            )
            return decision

    def is_approved(self, approval_id: str, action_hash: str) -> bool:
        """True iff the approval is 'approved' and action_hash is one of its bound hashes."""
        row = self.conn.execute(
            "SELECT status, action_hashes_json FROM approvals WHERE approval_id = ?",
            (approval_id,),
        ).fetchone()
        if row is None or row["status"] != "approved":
            return False
        return action_hash in json.loads(row["action_hashes_json"])

    def thread_of(self, approval_id: str) -> str | None:
        """The thread an approval belongs to — how `roc approve <id>` finds what to resume."""
        row = self.conn.execute(
            "SELECT thread_id FROM approvals WHERE approval_id = ?", (approval_id,)
        ).fetchone()
        return str(row["thread_id"]) if row is not None else None

    def pending_for(self, thread_id: str) -> ApprovalRequest | None:
        """The most recent pending approval for a thread, if any."""
        row = self.conn.execute(
            "SELECT request_json FROM approvals WHERE thread_id = ? AND status = 'pending' "
            "ORDER BY requested_at DESC LIMIT 1",
            (thread_id,),
        ).fetchone()
        if row is None:
            return None
        return ApprovalRequest.model_validate_json(row["request_json"])
