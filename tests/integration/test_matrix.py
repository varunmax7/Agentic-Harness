"""The eval matrix runner (§9.13.2/§9.13.3), end to end through the real graph in oracle
mode (no network, model quality removed — same rationale as test_graph_e2e.py)."""

from pathlib import Path

import pytest

from roc.eval.matrix import (
    ABLATION_MECHANISMS,
    MatrixOptions,
    ablation_cells,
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


def test_two_prompt_sets_into_the_same_run_set_do_not_collide(tmp_path: Path) -> None:
    """§9.13.3's `roc eval prompts --sets v1,v2` calls run_matrix once per set into the same
    run_set_id, same (scenario, cell, repeat) each time — only prompt_set differs."""
    cells = resolve_cells(["f0-on"])
    run_set_id = "rs-prompts-ab"
    for prompt_set in ("v1", "v2"):
        opts = MatrixOptions(
            scenario_ids=["S01"],
            cells=cells,
            repeats=1,
            llm_mode="oracle",
            prompts=prompt_set,
            kind="prompts",
        )
        run_matrix(opts, run_set_id=run_set_id, var_dir=tmp_path)

    records = load_records(run_set_id, var_dir=tmp_path)
    assert len(records) == 2
    assert {r["prompt_set"] for r in records} == {"v1", "v2"}
    assert all(r["scenario_id"] == "S01" and r["cell"] == "f0-on" for r in records)


def test_ablation_cells_run_healing_on_with_one_mechanism_disabled(tmp_path: Path) -> None:
    """§9.13.5 #9's `roc eval ablation`: `faults`-on, healing on, one mechanism disabled per
    cell — each cell's `disable_mechanism` and `config_hash` must actually differ, so the
    knob is real even before P8's healing code is wired in to read it (see matrix.py's
    module docstring)."""
    cells = ablation_cells(["retry", "fallback"], faults="f30")
    opts = MatrixOptions(
        scenario_ids=["S01"], cells=cells, repeats=1, llm_mode="oracle", kind="ablation"
    )
    run_set_id = run_matrix(opts, run_set_id="rs-ablation-test", var_dir=tmp_path)
    records = load_records(run_set_id, var_dir=tmp_path)

    assert {r["cell"] for r in records} == {"no-retry", "no-fallback"}
    by_cell = {r["cell"]: r for r in records}
    assert by_cell["no-retry"]["disable_mechanism"] == "retry"
    assert by_cell["no-fallback"]["disable_mechanism"] == "fallback"
    assert by_cell["no-retry"]["healing"] is True
    assert by_cell["no-retry"]["config_hash"] != by_cell["no-fallback"]["config_hash"]


def test_ablation_cells_rejects_unknown_mechanism() -> None:
    with pytest.raises(ValueError, match="unknown mechanism"):
        ablation_cells(["retry", "not-a-mechanism"])  # type: ignore[list-item]


def test_ablation_cells_default_covers_every_mechanism() -> None:
    cells = ablation_cells()
    assert {c.disable_mechanism for c in cells} == set(ABLATION_MECHANISMS)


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
