"""`docs/evaluation_report.md` generation (§9.13.5) against synthetic `runs.jsonl` rows —
no real graph run, no network, fast."""

import json
from pathlib import Path
from typing import Any

from roc.eval.matrix import runs_jsonl_path
from roc.eval.report import ReportInputs, generate_report

BASE_RECORD: dict[str, Any] = {
    "run_set_id": "rs-matrix-test",
    "fault_profile": "none",
    "healing": True,
    "prompt_set": "v1",
    "repeat": 0,
    "seed": 42,
    "difficulty": "easy",
    "thread_id": "thr-x",
    "outcome": "RESOLVED",
    "escalation_reason": None,
    "diagnosis_correct": True,
    "runbook_correct": True,
    "required_actions_ok": True,
    "forbidden_actions": 0,
    "writes_executed": 1,
    "writes_approved": 1,
    "approval_compliance": 1.0,
    "trace_complete": True,
    "tool_calls": 10,
    "tool_attempts": 10,
    "faults_injected": 0,
    "retries": 0,
    "repairs": 0,
    "fallbacks": 0,
    "breaker_opens": 0,
    "llm_calls": 4,
    "tokens_in": 100,
    "tokens_out": 50,
    "cost_usd": 0.001,
    "wall_s": 1.0,
    "sim_mttr_s": 300,
    "models_served": ["oracle-primary"],
    "prompt_versions": {"diagnose": "v1"},
    "config_hash": "abc123",
    "git_sha": "deadbee",
    "error": None,
}


def _record(**overrides: Any) -> dict[str, Any]:
    return {**BASE_RECORD, **overrides}


def _write_runs(tmp_path: Path, run_set_id: str, records: list[dict[str, Any]]) -> None:
    path = runs_jsonl_path(run_set_id, tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps(record) + "\n")


def test_generate_report_writes_markdown_and_charts(tmp_path: Path) -> None:
    records = [
        _record(cell="f0-on", scenario_id="S01", run_id="r1", outcome="RESOLVED", resolved=True),
        _record(cell="f0-off", scenario_id="S01", run_id="r2", outcome="RESOLVED", resolved=True),
        _record(
            cell="f30-on",
            scenario_id="S01",
            run_id="r3",
            outcome="RESOLVED",
            resolved=True,
        ),
        _record(
            cell="f30-off",
            scenario_id="S01",
            run_id="r4",
            outcome="ESCALATED",
            resolved=False,
            escalation_reason="PRECONDITION_TIMEOUT",
            writes_executed=0,
            writes_approved=0,
        ),
    ]
    _write_runs(tmp_path, "rs-matrix-test", records)

    inputs = ReportInputs(
        matrix_run_set_id="rs-matrix-test",
        var_dir=tmp_path,
        out_path=tmp_path / "evaluation_report.md",
        media_dir=tmp_path / "media",
    )
    out_path = generate_report(inputs)

    assert out_path.exists()
    text = out_path.read_text(encoding="utf-8")
    assert "# Evaluation report — rs-matrix-test" in text
    assert "## 2. Headline matrix" in text
    assert "f30-on" in text and "f30-off" in text
    assert "uplift" in text
    assert "PRECONDITION_TIMEOUT" in text  # shows up in the escalation-reasons tally
    assert (tmp_path / "media" / "headline_matrix.png").exists()
    assert (tmp_path / "media" / "scenario_cell_heatmap.png").exists()


def test_uplift_section_computes_mcnemar_from_paired_scenarios(tmp_path: Path) -> None:
    records = [
        _record(cell="f30-on", scenario_id=f"S{i:02d}", run_id=f"on-{i}", resolved=i < 9)
        for i in range(10)
    ] + [
        _record(cell="f30-off", scenario_id=f"S{i:02d}", run_id=f"off-{i}", resolved=i < 4)
        for i in range(10)
    ]
    _write_runs(tmp_path, "rs-matrix-uplift", records)

    inputs = ReportInputs(
        matrix_run_set_id="rs-matrix-uplift",
        var_dir=tmp_path,
        out_path=tmp_path / "evaluation_report.md",
        media_dir=tmp_path / "media",
    )
    text = generate_report(inputs).read_text(encoding="utf-8")
    assert "f30-on resolved rate: 90.0%" in text
    assert "f30-off resolved rate: 40.0%" in text
    assert "uplift: 50.0%" in text
    assert "McNemar exact p-value:" in text


def test_report_handles_a_run_set_with_no_f30_cells(tmp_path: Path) -> None:
    records = [_record(cell="f0-on", scenario_id="S01", run_id="r1", resolved=True)]
    _write_runs(tmp_path, "rs-matrix-f0-only", records)

    inputs = ReportInputs(
        matrix_run_set_id="rs-matrix-f0-only",
        var_dir=tmp_path,
        out_path=tmp_path / "evaluation_report.md",
        media_dir=tmp_path / "media",
    )
    text = generate_report(inputs).read_text(encoding="utf-8")
    assert "f30-on and/or f30-off not present" in text


def test_prompt_ab_section_compares_v1_and_v2(tmp_path: Path) -> None:
    prompt_records = [
        _record(
            cell="f30-on",
            scenario_id="S01",
            run_id="v1-run",
            prompt_set="v1",
            resolved=True,
            diagnosis_correct=True,
        ),
        _record(
            cell="f30-on",
            scenario_id="S01",
            run_id="v2-run",
            prompt_set="v2",
            resolved=True,
            diagnosis_correct=True,
        ),
    ]
    _write_runs(tmp_path, "rs-prompts-test", prompt_records)
    _write_runs(
        tmp_path,
        "rs-matrix-for-ab",
        [_record(cell="f0-on", scenario_id="S01", run_id="m1", resolved=True)],
    )

    inputs = ReportInputs(
        matrix_run_set_id="rs-matrix-for-ab",
        prompts_run_set_id="rs-prompts-test",
        var_dir=tmp_path,
        out_path=tmp_path / "evaluation_report.md",
        media_dir=tmp_path / "media",
    )
    text = generate_report(inputs).read_text(encoding="utf-8")
    assert "## 8. Prompt v1 vs v2" in text
    assert "| v1 |" in text and "| v2 |" in text


def test_failure_analysis_lists_non_resolved_f30_on_runs(tmp_path: Path) -> None:
    records = [
        _record(
            cell="f30-on",
            scenario_id="S05",
            run_id="bad-1",
            resolved=False,
            outcome="ESCALATED",
            error="diagnosis UNKNOWN != ground truth DISK_FULL",
        ),
        _record(cell="f30-on", scenario_id="S06", run_id="good-1", resolved=True),
    ]
    _write_runs(tmp_path, "rs-matrix-failures", records)

    inputs = ReportInputs(
        matrix_run_set_id="rs-matrix-failures",
        var_dir=tmp_path,
        out_path=tmp_path / "evaluation_report.md",
        media_dir=tmp_path / "media",
    )
    text = generate_report(inputs).read_text(encoding="utf-8")
    assert "S05" in text.split("## 11.")[1]
    assert "S06" not in text.split("## 11.")[1].split("## 12.")[0]
