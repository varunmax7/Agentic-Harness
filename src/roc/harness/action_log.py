"""Action log (implementation.md §9.8.4): one row per idempotency key.

`start` is INSERT OR IGNORE so a crash-and-retry of the same write never produces a second
row; the executor uses `get()` to detect "already succeeded" and report `replayed: true`
instead of calling the tool again.
"""

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from roc.domain.ids import canonical_json
from roc.harness.db import begin_immediate


@dataclass(frozen=True)
class ActionLogEntry:
    idempotency_key: str
    approval_id: str
    tool: str
    args: dict[str, Any]
    status: Literal["started", "succeeded", "failed"]
    result: dict[str, Any] | None
    attempts: int
    started_at: str
    finished_at: str | None


class ActionLog:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def start(
        self,
        key: str,
        approval_id: str,
        tool: str,
        args: dict[str, Any],
        now: datetime | None = None,
    ) -> None:
        now = now or datetime.now(UTC)
        with begin_immediate(self.conn):
            self.conn.execute(
                "INSERT OR IGNORE INTO action_log "
                "(idempotency_key, approval_id, tool, args_json, status, attempts, started_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (key, approval_id, tool, canonical_json(args), "started", 1, now.isoformat()),
            )

    def finish(
        self, key: str, ok: bool, result: dict[str, Any], now: datetime | None = None
    ) -> None:
        now = now or datetime.now(UTC)
        status: Literal["succeeded", "failed"] = "succeeded" if ok else "failed"
        with begin_immediate(self.conn):
            self.conn.execute(
                "UPDATE action_log SET status = ?, result_json = ?, finished_at = ? "
                "WHERE idempotency_key = ?",
                (status, canonical_json(result), now.isoformat(), key),
            )

    def get(self, key: str) -> ActionLogEntry | None:
        row = self.conn.execute(
            "SELECT idempotency_key, approval_id, tool, args_json, status, result_json, "
            "attempts, started_at, finished_at FROM action_log WHERE idempotency_key = ?",
            (key,),
        ).fetchone()
        if row is None:
            return None

        return ActionLogEntry(
            idempotency_key=row["idempotency_key"],
            approval_id=row["approval_id"],
            tool=row["tool"],
            args=json.loads(row["args_json"]),
            status=row["status"],
            result=json.loads(row["result_json"]) if row["result_json"] is not None else None,
            attempts=row["attempts"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )
