"""Long-term incident memory (§9.9.1, P7.1).

Chroma holds one document per past incident; `harness.db`'s `incidents` table holds the same
incidents' structured fields. Nothing here decides anything: `recall()` returns hints that the
`diagnose` prompt is explicitly told may be wrong ("evidence always wins over memory"), and
every recalled document is untrusted data (I8).

Two client shapes, per §9.9.1:

* persistent (`var/chroma`, collection `incidents_v1`) — CLI runs, the console and the crash
  tests, so live incidents accumulate and survive a crash;
* ephemeral with a per-run collection `incidents_<run_id>` — `roc eval` runs, so one run's
  upserts can never be recalled by another (I10). Isolation comes from the collection name,
  not the client: Chroma clients inside one process can share the same in-memory system.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from roc.domain.enums import RootCause
from roc.domain.report import IncidentReport, MemoryHit
from roc.harness.db import HarnessConn
from roc.harness.errors import MemoryUnavailable
from roc.harness.memory.embeddings import build_embedding_function

if TYPE_CHECKING:  # pragma: no cover - import-time typing only
    from chromadb.api import ClientAPI
    from chromadb.api.models.Collection import Collection

DEFAULT_SEED_PATH = Path("data/memory_seed/past_incidents.jsonl")
DEFAULT_COLLECTION = "incidents_v1"
Source = Literal["seed", "live"]


class PastIncident(BaseModel):
    """One `data/memory_seed/past_incidents.jsonl` line, and the shape `upsert` reduces a
    full `IncidentReport` to."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    incident_id: str
    date: str
    job_id: str
    root_cause: RootCause
    # Null in the three ESCALATED seed records (no runbook matched) — frozen data (I12), so
    # the model widens rather than the file being "fixed".
    runbook_id: str | None = None
    summary: str
    resolution: str
    signals: list[str]
    outcome: str

    @property
    def document(self) -> str:
        """§9.9.1's document text — the only thing that gets embedded."""
        return (
            f"{self.job_id} {self.root_cause.value} | {self.summary} | "
            f"signals: {'; '.join(self.signals)} | fix: {self.resolution}"
        )

    def metadata(self, source: Source) -> dict[str, str]:
        return {
            "incident_id": self.incident_id,
            "date": self.date,
            "job_id": self.job_id,
            "root_cause": self.root_cause.value,
            "runbook_id": self.runbook_id or "",
            "outcome": self.outcome,
            "source": source,
        }


def load_seed(path: Path = DEFAULT_SEED_PATH) -> list[PastIncident]:
    """Parse the frozen seed file (I12: read-only, never rewritten)."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise MemoryUnavailable(f"cannot read the memory seed at {path}: {exc}") from exc
    records: list[PastIncident] = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            records.append(PastIncident.model_validate(json.loads(line)))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise MemoryUnavailable(f"{path}:{number} is not a valid seed record: {exc}") from exc
    return records


def report_to_record(
    report: IncidentReport,
    *,
    job_id: str | None = None,
    signals: list[str] | None = None,
) -> PastIncident:
    """The lossy projection of a finished run onto what memory stores.

    `job_id` and `signals` are the two facts a report does not carry in a usable form: the
    alert's job and the log lines that gave the incident away. `write_report` knows both and
    passes them; without them this falls back to the job the plan acted on and the narrative's
    own root-cause explanation, so `upsert(report)` alone still produces a sane document.
    """
    return PastIncident(
        incident_id=report.incident_id,
        date=str(report.business_date),
        job_id=job_id or _job_id_from(report),
        root_cause=report.root_cause or RootCause.UNKNOWN,
        runbook_id=report.runbook_id,
        summary=report.narrative.summary,
        resolution=", ".join(f"{a.tool}({_short_args(a.args)})" for a in report.actions)
        or "no write actions were executed",
        signals=signals if signals else [report.narrative.root_cause_explanation],
        outcome=report.outcome,
    )


def _job_id_from(report: IncidentReport) -> str:
    for action in report.actions:
        job_id = action.args.get("job_id")
        if isinstance(job_id, str):
            return job_id
    return report.incident_id


def _short_args(args: dict[str, Any]) -> str:
    return ", ".join(f"{k}={v}" for k, v in sorted(args.items()) if not isinstance(v, dict | list))


@dataclass
class LongTermMemory:
    """Thin, failure-tolerant wrapper over one Chroma collection.

    Every Chroma call is funnelled through `_guard`, which turns whatever the client raises
    into `MemoryUnavailable` — a `HarnessError`, so the `recall_memory` node can keep its
    "never fatal" contract while still catching only `HarnessError` (I4).
    """

    client: ClientAPI
    collection: Collection
    top_k: int = 3
    max_distance: float = 0.65
    conn: HarnessConn | None = None

    # ------------------------------------------------------------------ construction

    @staticmethod
    def _collection(client: ClientAPI, name: str, *, embeddings: str) -> Collection:
        # Cosine, not Chroma's default L2: `memory.max_distance` in harness.yaml is a cosine
        # distance (0 = identical, 1 = orthogonal, 2 = opposite).
        return client.get_or_create_collection(
            name=name,
            embedding_function=build_embedding_function(embeddings),  # type: ignore[arg-type]
            metadata={"hnsw:space": "cosine"},
        )

    @classmethod
    def persistent(
        cls,
        var_dir: Path,
        *,
        embeddings: str = "onnx",
        collection: str = DEFAULT_COLLECTION,
        top_k: int = 3,
        max_distance: float = 0.65,
        conn: HarnessConn | None = None,
    ) -> LongTermMemory:
        import chromadb

        path = var_dir / "chroma"
        path.mkdir(parents=True, exist_ok=True)
        client = chromadb.PersistentClient(path=str(path))
        return cls(
            client=client,
            collection=cls._collection(client, collection, embeddings=embeddings),
            top_k=top_k,
            max_distance=max_distance,
            conn=conn,
        )

    @classmethod
    def ephemeral(
        cls,
        run_id: str,
        *,
        embeddings: str = "hash",
        top_k: int = 3,
        max_distance: float = 0.65,
        conn: HarnessConn | None = None,
    ) -> LongTermMemory:
        """One eval run's private collection (`incidents_<run_id>`), seeded and then dropped."""
        import chromadb

        client = chromadb.EphemeralClient()
        return cls(
            client=client,
            collection=cls._collection(client, f"incidents_{run_id}", embeddings=embeddings),
            top_k=top_k,
            max_distance=max_distance,
            conn=conn,
        )

    # ------------------------------------------------------------------ writes

    def seed(self, path: Path = DEFAULT_SEED_PATH) -> int:
        """Import every seed record. Idempotent: ids are incident ids, and Chroma upserts."""
        records = load_seed(path)
        if not records:
            return 0
        self._guard(
            "seed",
            lambda: self.collection.upsert(
                ids=[r.incident_id for r in records],
                documents=[r.document for r in records],
                metadatas=[r.metadata("seed") for r in records],
            ),
        )
        return len(records)

    def upsert(
        self,
        report: IncidentReport,
        *,
        job_id: str | None = None,
        signals: list[str] | None = None,
    ) -> PastIncident:
        """Remember one finished incident. `incident_id` is the document id, so re-running
        `write_report` after a crash (CR5) leaves exactly one document behind (I3's spirit)."""
        record = report_to_record(report, job_id=job_id, signals=signals)
        self._guard(
            "upsert",
            lambda: self.collection.upsert(
                ids=[record.incident_id],
                documents=[record.document],
                metadatas=[record.metadata("live")],
            ),
        )
        self._mirror(record)
        return record

    def _mirror(self, record: PastIncident) -> None:
        """Keep `harness.db`'s `incidents` row in step with what memory now holds.

        `write_report` already updates the row for its own run; this is an idempotent
        `INSERT OR IGNORE` + `UPDATE` so the mirror holds whichever order they run in, and so
        a memory upsert from anywhere else (the console, a backfill) is still reflected in SQL.
        """
        if self.conn is None:
            return
        self.conn.execute(
            "INSERT OR IGNORE INTO incidents (incident_id, status) VALUES (?, ?)",
            (record.incident_id, record.outcome),
        )
        self.conn.execute(
            "UPDATE incidents SET root_cause = ?, runbook_id = ?, outcome = ? "
            "WHERE incident_id = ?",
            (
                record.root_cause.value,
                record.runbook_id or None,
                record.outcome,
                record.incident_id,
            ),
        )
        self.conn.commit()

    # ------------------------------------------------------------------ reads

    def recall(
        self,
        query: str,
        k: int | None = None,
        where: dict[str, Any] | None = None,
    ) -> list[MemoryHit]:
        """Nearest past incidents, filtered to `max_distance`. Order is nearest first."""
        n_results = k if k is not None else self.top_k
        if n_results <= 0 or not query.strip():
            return []
        count = self.count()
        if count == 0:
            return []
        result = self._guard(
            "recall",
            lambda: self.collection.query(
                query_texts=[query],
                n_results=min(n_results, count),
                where=where,
                include=["metadatas", "distances", "documents"],
            ),
        )
        return self._to_hits(result)

    def _to_hits(self, result: Any) -> list[MemoryHit]:
        metadatas = (result.get("metadatas") or [[]])[0] or []
        distances = (result.get("distances") or [[]])[0] or []
        documents = (result.get("documents") or [[]])[0] or []
        hits: list[MemoryHit] = []
        for metadata, distance, document in zip(metadatas, distances, documents, strict=False):
            if distance is None or float(distance) > self.max_distance:
                continue
            try:
                hits.append(
                    MemoryHit(
                        incident_id=str(metadata.get("incident_id", "")),
                        summary=str(document or "")[:600],
                        root_cause=RootCause(str(metadata.get("root_cause"))),
                        runbook_id=str(metadata.get("runbook_id", "")),
                        distance=round(float(distance), 4),
                        source="live" if metadata.get("source") == "live" else "seed",
                    )
                )
            except (ValidationError, ValueError):
                # A document written by an older schema is a hint we simply do not use;
                # dropping it must never take the run down with it.
                continue
        return hits

    def count(self) -> int:
        return int(self._guard("count", self.collection.count))

    def stats(self) -> dict[str, Any]:
        """What `roc memory stats` prints: how many documents, and from where."""
        total = self.count()
        by_source: dict[str, int] = {}
        by_root_cause: dict[str, int] = {}
        if total:
            got = self._guard(
                "stats",
                lambda: self.collection.get(include=["metadatas"]),
            )
            for metadata in got.get("metadatas") or []:
                source = str((metadata or {}).get("source", "unknown"))
                root_cause = str((metadata or {}).get("root_cause", "unknown"))
                by_source[source] = by_source.get(source, 0) + 1
                by_root_cause[root_cause] = by_root_cause.get(root_cause, 0) + 1
        return {
            "collection": self.collection.name,
            "documents": total,
            "by_source": dict(sorted(by_source.items())),
            "by_root_cause": dict(sorted(by_root_cause.items())),
        }

    # ------------------------------------------------------------------ teardown

    def drop(self) -> None:
        """Delete this run's collection — what an eval run does when it ends (§9.9.1)."""
        try:
            self.client.delete_collection(self.collection.name)
        except Exception as exc:  # noqa: BLE001 - teardown must never fail a finished run
            del exc

    def _guard(self, op: str, call: Any) -> Any:
        """Chroma raises its own exception types (and, on a missing ONNX model, bare
        `RuntimeError`/`OSError`). Nothing above this layer should know them, so they all
        become `MemoryUnavailable`, which is a `HarnessError`."""
        try:
            return call()
        except MemoryUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 - adapter boundary, re-raised as HarnessError
            raise MemoryUnavailable(f"chroma {op} failed: {type(exc).__name__}: {exc}") from exc
