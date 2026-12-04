"""Runbook loading, validation and the argument-constraint DSL (§9.4)."""

from roc.knowledge.runbooks import load_all_runbooks, match_plan, validate_all

RUNBOOKS = load_all_runbooks()


def test_exactly_12_runbooks() -> None:
    assert len(RUNBOOKS) == 12
    assert set(RUNBOOKS) == {f"RB-{i:02d}" for i in range(1, 13)}


def test_every_runbook_validates_clean() -> None:
    errors = validate_all()
    assert all(v == [] for v in errors.values()), errors


def test_match_plan_accepts_a_valid_plan() -> None:
    rb01 = RUNBOOKS["RB-01"]
    state = {"alert": {"job_id": "trade_enrichment", "business_date": "2026-12-02"}, "evidence": []}
    plan = [
        {
            "kind": "action",
            "tool": "purge_temp_files",
            "args": {"host": "batch-01", "path": "/batch/tmp"},
        },
        {
            "kind": "action",
            "tool": "rerun_job",
            "args": {"job_id": "trade_enrichment", "business_date": "2026-12-02"},
        },
    ]

    def confirm_reader(tool: str, args: dict) -> dict:
        return {"target": "batch-01", "metric": "disk_used_pct", "latest": 97.0, "series": []}

    result = match_plan(plan, rb01, state, confirm_reader=confirm_reader)
    assert result.ok, result.errors
    assert result.write_step_indexes == [0, 1]


def test_match_plan_rejects_an_unconfirmed_evidence_claim() -> None:
    rb01 = RUNBOOKS["RB-01"]
    state = {"alert": {"job_id": "trade_enrichment", "business_date": "2026-12-02"}, "evidence": []}
    plan = [
        {
            "kind": "action",
            "tool": "purge_temp_files",
            "args": {"host": "batch-01", "path": "/batch/tmp"},
        },
        {
            "kind": "action",
            "tool": "rerun_job",
            "args": {"job_id": "trade_enrichment", "business_date": "2026-12-02"},
        },
    ]

    def confirm_reader(tool: str, args: dict) -> dict:
        return {"target": "batch-01", "metric": "disk_used_pct", "latest": 40.0, "series": []}

    result = match_plan(plan, rb01, state, confirm_reader=confirm_reader)
    assert not result.ok


def test_match_plan_rejects_a_missing_required_step() -> None:
    rb01 = RUNBOOKS["RB-01"]
    state = {"alert": {"job_id": "trade_enrichment", "business_date": "2026-12-02"}, "evidence": []}
    plan = [
        {
            "kind": "action",
            "tool": "rerun_job",
            "args": {"job_id": "trade_enrichment", "business_date": "2026-12-02"},
        }
    ]
    result = match_plan(plan, rb01, state)
    assert not result.ok


def test_match_plan_rejects_an_extra_step_not_in_the_runbook() -> None:
    rb12 = RUNBOOKS["RB-12"]
    state = {
        "alert": {"job_id": "regulatory_report_gen", "business_date": "2026-12-02"},
        "evidence": [],
    }
    plan = [
        {
            "kind": "action",
            "tool": "trigger_job",
            "args": {"job_id": "regulatory_report_gen", "business_date": "2026-12-02"},
        },
        {"kind": "action", "tool": "restart_service", "args": {"service": "settle-conn-pool"}},
    ]
    result = match_plan(plan, rb12, state)
    assert not result.ok


def test_match_plan_handles_nested_param_constraints() -> None:
    rb11 = RUNBOOKS["RB-11"]
    state = {"alert": {"job_id": "clearing_recon", "business_date": "2026-12-02"}}
    good = [
        {
            "kind": "action",
            "tool": "rerun_job",
            "args": {
                "job_id": "clearing_recon",
                "business_date": "2026-12-02",
                "params": {"chunk_size": 5000},
            },
        }
    ]
    bad = [
        {
            "kind": "action",
            "tool": "rerun_job",
            "args": {
                "job_id": "clearing_recon",
                "business_date": "2026-12-02",
                "params": {"chunk_size": 50000},
            },
        }
    ]
    assert match_plan(good, rb11, state).ok
    assert not match_plan(bad, rb11, state).ok


def test_optional_step_may_be_skipped() -> None:
    rb05 = RUNBOOKS["RB-05"]
    state = {
        "alert": {"job_id": "trade_enrichment", "business_date": "2026-12-02"},
        "diagnosis": {"affected": {"job_id": "trade_enrichment"}},
        "evidence": [],
    }
    plan = [
        {
            "kind": "action",
            "tool": "refresh_reference_data",
            "args": {"dataset": "fx_rates", "business_date": "2026-12-02"},
        },
        {
            "kind": "action",
            "tool": "rerun_job",
            "args": {"job_id": "trade_enrichment", "business_date": "2026-12-02"},
        },
    ]
    result = match_plan(plan, rb05, state)
    assert result.ok, result.errors
