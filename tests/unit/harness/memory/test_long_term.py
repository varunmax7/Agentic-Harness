"""Long-term memory (§9.9.1, P7.1).

Everything here runs on `ROC_EMBEDDINGS=hash` (the suite-wide default in `tests/conftest.py`):
deterministic, offline, no ONNX model. The one test that is specifically about the real
embedding is marked `slow` and sets `onnx` itself.
"""

import json
from datetime import UTC, date, datetime

import pytest

from roc.config import build_config
from roc.domain.enums import RootCause
from roc.domain.execution import ExecutedAction
from roc.domain.report import IncidentReport, ReportNarrative
from roc.harness.db import connect, migrate
from roc.harness.errors import MemoryUnavailable
from roc.harness.memory.long_term import (
    DEFAULT_SEED_PATH,
    LongTermMemory,
    PastIncident,
    load_seed,
    report_to_record,
)

LATE_FILE_QUERY = "FileNotFoundError obligation file missing settlement"


def memory(run_id: str, **kwargs) -> LongTermMemory:
    max_distance = build_config().harness.memory.distance_for("hash")
    return LongTermMemory.ephemeral(run_id, embeddings="hash", max_distance=max_distance, **kwargs)


def report(incident_id: str = "INC-20261202-S01-abc", outcome: str = "RESOLVED") -> IncidentReport:
    return IncidentReport(
        incident_id=incident_id,
        outcome=outcome,  # type: ignore[arg-type]
        severity="P1",
        business_date=date(2026, 12, 2),
        detected_at=datetime(2026, 12, 3, 2, 7, tzinfo=UTC),
        closed_at=datetime(2026, 12, 3, 2, 20, tzinfo=UTC),
        sim_mttr_s=780.0,
        root_cause=RootCause.LATE_INPUT_FILE,
        runbook_id="RB-07",
        narrative=ReportNarrative(
            title="settlement_batch: late NSE obligation file",
            summary="The NSE obligation file landed late; the batch was rerun once it arrived.",
            root_cause_explanation="FileNotFoundError on landing/nse/obligation_20261202.csv",
            lessons=[],
            prevention=[],
            cert_in_reportable=False,
            cert_in_rationale="operational failure, no security compromise",
        ),
        timeline=[],
        actions=[
            ExecutedAction(
                step_index=1,
                tool="rerun_job",
                args={"job_id": "settlement_batch", "business_date": "2026-12-02"},
                idempotency_key="idem-1",
                approval_id="APR-1",
                ok=True,
                replayed=False,
                attempts=1,
                result={"accepted": True},
            )
        ],
        approvals=[],
        verification=None,
        escalation=None,
        healing_summary={},
        ai_involvement={},
    )


# --------------------------------------------------------------------------------- seed file


def test_seed_file_parses_to_thirty_records():
    records = load_seed(DEFAULT_SEED_PATH)
    assert len(records) == 30
    assert {r.outcome for r in records} == {"RESOLVED", "ESCALATED"}
    # The three ESCALATED records have no runbook — frozen data (I12), so the model allows it.
    assert [r.runbook_id for r in records if r.outcome == "ESCALATED"] == [None, None, None]


def test_seed_file_document_text_follows_the_spec_shape():
    record = load_seed(DEFAULT_SEED_PATH)[0]
    document = record.document
    assert document.startswith(f"{record.job_id} {record.root_cause.value} | ")
    assert "signals: " in document and "fix: " in document


def test_a_malformed_seed_line_is_a_harness_error(tmp_path):
    path = tmp_path / "seed.jsonl"
    path.write_text('{"incident_id": "INC-1"}\n', encoding="utf-8")
    with pytest.raises(MemoryUnavailable):
        load_seed(path)


# ------------------------------------------------------------------------------ seed / recall


def test_seed_is_idempotent():
    store = memory("idem-seed")
    assert store.seed() == 30
    assert store.count() == 30
    store.seed()
    assert store.count() == 30


def test_recall_for_s01_returns_a_late_file_incident_in_the_top_three():
    store = memory("recall-s01")
    store.seed()
    hits = store.recall(LATE_FILE_QUERY, 3, {"outcome": "RESOLVED"})
    assert hits, "the S01-shaped query recalled nothing at all"
    assert RootCause.LATE_INPUT_FILE in [hit.root_cause for hit in hits]
    assert hits == sorted(hits, key=lambda hit: hit.distance), "hits must be nearest-first"


def test_recall_filters_out_escalated_incidents():
    store = memory("recall-resolved-only")
    store.seed()
    hits = store.recall("no runbook matched, escalated to on-call", 10, {"outcome": "RESOLVED"})
    assert all(hit.root_cause is not RootCause.UNKNOWN for hit in hits)


def test_recall_drops_hits_beyond_max_distance():
    store = memory("recall-threshold")
    store.seed()
    store.max_distance = 0.0
    assert store.recall(LATE_FILE_QUERY, 3) == []


def test_recall_on_an_empty_collection_is_empty_not_an_error():
    assert memory("recall-empty").recall(LATE_FILE_QUERY, 3) == []


@pytest.mark.slow
def test_recall_for_s01_also_works_with_the_real_onnx_embedding(monkeypatch):
    """The `onnx` path, with the spec's own `max_distance`. Needs the model on disk
    (`roc doctor --warm-cache`), so it is excluded from the fast suite."""
    monkeypatch.setenv("ROC_EMBEDDINGS", "onnx")
    store = LongTermMemory.ephemeral(
        "recall-onnx",
        embeddings="onnx",
        max_distance=build_config().harness.memory.max_distance,
    )
    store.seed()
    hits = store.recall(LATE_FILE_QUERY, 3, {"outcome": "RESOLVED"})
    assert RootCause.LATE_INPUT_FILE in [hit.root_cause for hit in hits]


# ---------------------------------------------------------------------------------- upsert


def test_upsert_is_idempotent_one_document_per_incident():
    store = memory("upsert-idem")
    store.upsert(report())
    store.upsert(report())
    assert store.count() == 1
    assert store.stats()["by_source"] == {"live": 1}


def test_an_upserted_incident_is_recalled_as_a_live_hit():
    store = memory("upsert-recall")
    store.upsert(report())
    # A query sharing vocabulary with the upserted document — the point of this test is the
    # live/seed labelling and idempotent id, not distance calibration (covered above).
    query = "settlement_batch NSE obligation file landed late FileNotFoundError"
    hits = store.recall(query, 3, {"outcome": "RESOLVED"})
    assert [hit.source for hit in hits] == ["live"]
    assert hits[0].incident_id == "INC-20261202-S01-abc"


def test_upsert_in_one_run_is_invisible_to_another_run_I10():
    run_a, run_b = memory("iso-A"), memory("iso-B")
    run_a.upsert(report())
    assert run_a.count() == 1
    assert run_b.count() == 0
    assert run_b.recall(LATE_FILE_QUERY, 3) == []


def test_upsert_mirrors_the_structured_fields_into_the_incidents_table(tmp_path):
    conn = connect(tmp_path / "harness.db")
    migrate(conn)
    store = memory("mirror", conn=conn)
    store.upsert(report())
    row = conn.execute(
        "SELECT root_cause, runbook_id, outcome FROM incidents WHERE incident_id = ?",
        ("INC-20261202-S01-abc",),
    ).fetchone()
    assert (row["root_cause"], row["runbook_id"], row["outcome"]) == (
        "LATE_INPUT_FILE",
        "RB-07",
        "RESOLVED",
    )
    conn.close()


def test_report_to_record_uses_the_supplied_job_id_and_signals():
    record = report_to_record(report(), job_id="settlement_batch", signals=["FileNotFoundError: x"])
    assert record.job_id == "settlement_batch"
    assert record.signals == ["FileNotFoundError: x"]
    assert "rerun_job" in record.resolution


def test_report_to_record_falls_back_to_the_job_the_plan_acted_on():
    record = report_to_record(report())
    assert record.job_id == "settlement_batch"
    assert record.signals == [report().narrative.root_cause_explanation]


# ----------------------------------------------------------------------------------- stats


def test_stats_counts_by_source_and_root_cause():
    store = memory("stats")
    store.seed()
    store.upsert(report())
    stats = store.stats()
    assert stats["documents"] == 31
    assert stats["by_source"] == {"live": 1, "seed": 30}
    assert stats["by_root_cause"]["LATE_INPUT_FILE"] == 4  # 3 seeded + the live one


def test_the_seed_file_itself_is_never_rewritten_I12():
    before = DEFAULT_SEED_PATH.read_bytes()
    store = memory("i12")
    store.seed()
    store.upsert(report())
    assert DEFAULT_SEED_PATH.read_bytes() == before


def test_a_past_incident_round_trips_through_json():
    record = load_seed(DEFAULT_SEED_PATH)[0]
    assert PastIncident.model_validate(json.loads(record.model_dump_json())) == record
