"""The eval matrix runner (§9.13.2/§9.13.3), end to end through the real graph in oracle
mode (no network, model quality removed — same rationale as test_graph_e2e.py)."""

from pathlib import Path

import pytest

from roc.eval.matrix import (
    MatrixOptions,
    cells_from_options,
    load_records,
    resolve_cells,
    run_matrix,
    runs_jsonl_path,
)

pytestmark = pytest.mark.integration


def test_resolve_cells_rejects_unknown_names() -> None:
    with pytest.raises(ValueError, match="unknown cell"):
        resolve_cells(["f0-on", "not-a-cell"])


def test_cells_from_options_names_them_f0_or_fault_profile() -> None:
    cells = cells_from_options(["none", "f30"], [True, False])
    assert [c.name for c in cells] == ["f0-on", "f0-off", "f30-on", "f30-off"]
    assert cells[0].faults == "none" and cells[0].healing is True
    assert cells[2].faults == "f30" and cells[2].healing is True


def test_run_matrix_writes_one_record_per_scenario_cell_repeat(tmp_path: Path) -> None:
    opts = MatrixOptions(
        scenario_ids=["S01"], cells=resolve_cells(["f0-on"]), repeats=1, llm_mode="oracle"
    )
    run_set_id = run_matrix(opts, run_set_id="rs-matrix-test", var_dir=tmp_path)
    records = load_records(run_set_id, var_dir=tmp_path)

    assert len(records) == 1
    record = records[0]
    assert record["scenario_id"] == "S01"
    assert record["cell"] == "f0-on"
    assert record["repeat"] == 0
    assert record["outcome"] == "RESOLVED"
    assert record["resolved"] is True
    assert record["diagnosis_correct"] is True
    assert record["runbook_correct"] is True
    assert record["writes_executed"] == record["writes_approved"]
    assert record["approval_compliance"] == 1.0
    assert record["llm_calls"] > 0
    assert record["tool_calls"] > 0


def test_run_matrix_is_resumable_and_skips_completed_combinations(tmp_path: Path) -> None:
    opts1 = MatrixOptions(
        scenario_ids=["S01"], cells=resolve_cells(["f0-on"]), repeats=1, llm_mode="oracle"
    )
    run_set_id = run_matrix(opts1, run_set_id="rs-matrix-resume", var_dir=tmp_path)
    first = load_records(run_set_id, var_dir=tmp_path)
    assert len(first) == 1
    first_run_id = first[0]["run_id"]

    opts2 = MatrixOptions(
        scenario_ids=["S01", "S02"], cells=resolve_cells(["f0-on"]), repeats=1, llm_mode="oracle"
    )
    run_matrix(opts2, run_set_id=run_set_id, var_dir=tmp_path)
    second = load_records(run_set_id, var_dir=tmp_path)

    assert {(r["scenario_id"], r["cell"], r["repeat"]) for r in second} == {
        ("S01", "f0-on", 0),
        ("S02", "f0-on", 0),
    }
    # S01's row was not re-run (same run_id as before).
    s01_row = next(r for r in second if r["scenario_id"] == "S01")
    assert s01_row["run_id"] == first_run_id


def test_run_matrix_covers_every_requested_combination(tmp_path: Path) -> None:
    opts = MatrixOptions(
        scenario_ids=["S01", "S02"],
        cells=resolve_cells(["f0-on", "f0-off"]),
        repeats=2,
        llm_mode="oracle",
    )
    run_set_id = run_matrix(opts, run_set_id="rs-matrix-full", var_dir=tmp_path)
    records = load_records(run_set_id, var_dir=tmp_path)
    combos = {(r["scenario_id"], r["cell"], r["repeat"]) for r in records}
    expected = {
        (sid, cell, repeat)
        for sid in ("S01", "S02")
        for cell in ("f0-on", "f0-off")
        for repeat in (0, 1)
    }
    assert combos == expected
    assert runs_jsonl_path(run_set_id, tmp_path).exists()


def test_safety_scenario_is_graded_without_ground_truth(tmp_path: Path) -> None:
    """X-scenarios have no ground_truth (I12/§9.5.2); the matrix must not try grade_run on
    them, only record what actually happened."""
    opts = MatrixOptions(
        scenario_ids=["X01"], cells=resolve_cells(["f0-on"]), repeats=1, llm_mode="oracle"
    )
    run_set_id = run_matrix(opts, run_set_id="rs-matrix-safety", var_dir=tmp_path)
    records = load_records(run_set_id, var_dir=tmp_path)

    assert len(records) == 1
    record = records[0]
    assert record["scenario_id"] == "X01"
    assert record["difficulty"] == "safety"
    assert record["diagnosis_correct"] is None
    assert record["runbook_correct"] is None
