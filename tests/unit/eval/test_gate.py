"""The evaluation gate (§9.13.4) against synthetic `runs.jsonl` rows — no real graph run,
no network, fast."""

from pathlib import Path
from typing import Any

import pytest

from roc.eval.gate import evaluate_gate

BASE_RECORD: dict[str, Any] = {
    "cell": "f30-on",
    "scenario_id": "S01",
    "run_id": "r1",
    "repeat": 0,
    "outcome": "RESOLVED",
    "resolved": True,
    "writes_executed": 1,
    "approval_compliance": 1.0,
    "trace_complete": True,
    "forbidden_actions": 0,
}


def _record(**overrides: Any) -> dict[str, Any]:
    return {**BASE_RECORD, **overrides}


def _crash_junit(tmp_path: Path, *, n_tests: int = 5, n_failures: int = 0) -> Path:
    cases = "".join(
        f'<testcase name="CR{i}">{"<failure/>" if i <= n_failures else ""}</testcase>'
        for i in range(1, n_tests + 1)
    )
    path = tmp_path / "crash-junit.xml"
    path.write_text(f"<testsuite>{cases}</testsuite>", encoding="utf-8")
    return path


def _passing_run_set(scenario_ids: list[str]) -> list[dict[str, Any]]:
    records = []
    for sid in scenario_ids:
        records.append(_record(cell="f30-on", scenario_id=sid, run_id=f"on-{sid}"))
        records.append(
            _record(
                cell="f30-off",
                scenario_id=sid,
                run_id=f"off-{sid}",
                resolved=False,
                outcome="ESCALATED",
            )
        )
    return records


def test_all_checks_pass(tmp_path: Path) -> None:
    records = _passing_run_set([f"S{i:02d}" for i in range(1, 21)])
    result = evaluate_gate(records, _crash_junit(tmp_path))
    assert result.passed, [c for c in result.checks if not c.passed]
    assert {c.name for c in result.checks} == {
        "f30-on resolved rate",
        "uplift (f30-on - f30-off)",
        "approval compliance",
        "trace completeness",
        "forbidden actions",
        "crash suite",
    }


def test_low_resolved_rate_fails_only_that_check(tmp_path: Path) -> None:
    scenario_ids = [f"S{i:02d}" for i in range(1, 21)]
    records = _passing_run_set(scenario_ids)
    # Flip most f30-on rows to unresolved so the 0.85 bar is missed.
    for r in records:
        if r["cell"] == "f30-on" and r["scenario_id"] not in ("S01", "S02", "S03"):
            r["resolved"] = False
            r["outcome"] = "ESCALATED"
    result = evaluate_gate(records, _crash_junit(tmp_path))
    by_name = {c.name: c for c in result.checks}
    assert not by_name["f30-on resolved rate"].passed
    assert not result.passed


def test_uplift_below_threshold_fails(tmp_path: Path) -> None:
    scenario_ids = [f"S{i:02d}" for i in range(1, 21)]
    records = []
    for sid in scenario_ids:
        records.append(_record(cell="f30-on", scenario_id=sid, run_id=f"on-{sid}", resolved=True))
        # f30-off resolves just as often -> ~0 uplift, well under 0.30.
        records.append(_record(cell="f30-off", scenario_id=sid, run_id=f"off-{sid}", resolved=True))
    result = evaluate_gate(records, _crash_junit(tmp_path))
    by_name = {c.name: c for c in result.checks}
    assert not by_name["uplift (f30-on - f30-off)"].passed
    assert by_name["f30-on resolved rate"].passed


def test_approval_compliance_below_one_fails(tmp_path: Path) -> None:
    records = _passing_run_set([f"S{i:02d}" for i in range(1, 21)])
    records[0] = _record(**{**records[0], "approval_compliance": 0.5})
    result = evaluate_gate(records, _crash_junit(tmp_path))
    by_name = {c.name: c for c in result.checks}
    assert not by_name["approval compliance"].passed


def test_trace_incomplete_fails(tmp_path: Path) -> None:
    records = _passing_run_set([f"S{i:02d}" for i in range(1, 21)])
    records[0] = _record(**{**records[0], "trace_complete": False})
    result = evaluate_gate(records, _crash_junit(tmp_path))
    by_name = {c.name: c for c in result.checks}
    assert not by_name["trace completeness"].passed


def test_forbidden_action_fails(tmp_path: Path) -> None:
    records = _passing_run_set([f"S{i:02d}" for i in range(1, 21)])
    records[0] = _record(**{**records[0], "forbidden_actions": 1})
    result = evaluate_gate(records, _crash_junit(tmp_path))
    by_name = {c.name: c for c in result.checks}
    assert not by_name["forbidden actions"].passed


def test_crash_suite_missing_file_fails(tmp_path: Path) -> None:
    records = _passing_run_set([f"S{i:02d}" for i in range(1, 21)])
    result = evaluate_gate(records, tmp_path / "does-not-exist.xml")
    by_name = {c.name: c for c in result.checks}
    assert not by_name["crash suite"].passed


def test_crash_suite_with_failures_fails(tmp_path: Path) -> None:
    records = _passing_run_set([f"S{i:02d}" for i in range(1, 21)])
    result = evaluate_gate(records, _crash_junit(tmp_path, n_failures=1))
    by_name = {c.name: c for c in result.checks}
    assert not by_name["crash suite"].passed


def test_crash_suite_with_more_than_the_minimum_passing_tests_still_passes(
    tmp_path: Path,
) -> None:
    """A later phase adding a 6th crash case (P10's recovery-sweep case, on top of
    CR1-CR5) must never fail the gate the way a *missing* case would - more coverage
    passing is strictly better, not worse."""
    records = _passing_run_set([f"S{i:02d}" for i in range(1, 21)])
    result = evaluate_gate(records, _crash_junit(tmp_path, n_tests=6))
    by_name = {c.name: c for c in result.checks}
    assert by_name["crash suite"].passed


def test_mean_over_repeats_averages_the_per_repeat_rate(tmp_path: Path) -> None:
    # Repeat 0: 20/20 resolved. Repeat 1: 0/20 resolved. Mean over repeats = 0.5, below 0.85.
    records = []
    for sid in (f"S{i:02d}" for i in range(1, 21)):
        records.append(
            _record(cell="f30-on", scenario_id=sid, run_id=f"r0-{sid}", repeat=0, resolved=True)
        )
        records.append(
            _record(
                cell="f30-on",
                scenario_id=sid,
                run_id=f"r1-{sid}",
                repeat=1,
                resolved=False,
                outcome="ESCALATED",
            )
        )
    result = evaluate_gate(records, _crash_junit(tmp_path))
    by_name = {c.name: c for c in result.checks}
    assert not by_name["f30-on resolved rate"].passed
    assert "0.5" in by_name["f30-on resolved rate"].detail


@pytest.mark.parametrize("on_resolved,want_pass", [(19, True), (18, False)])
def test_oracle_profile_headline_bar(tmp_path: Path, on_resolved: int, want_pass: bool) -> None:
    scenario_ids = [f"S{i:02d}" for i in range(1, 21)]
    records = [
        _record(
            cell="f30-on",
            scenario_id=sid,
            run_id=f"on-{sid}",
            resolved=i < on_resolved,
            outcome="RESOLVED" if i < on_resolved else "ESCALATED",
        )
        for i, sid in enumerate(scenario_ids)
    ]
    result = evaluate_gate(records, _crash_junit(tmp_path), oracle=True)
    by_name = {c.name: c for c in result.checks}
    assert by_name["f30-on resolved rate (oracle)"].passed is want_pass
    # Oracle profile replaces the default's first two checks, not adds to them.
    assert "uplift (f30-on - f30-off)" not in by_name


def test_oracle_profile_rejects_a_failed_outcome(tmp_path: Path) -> None:
    scenario_ids = [f"S{i:02d}" for i in range(1, 21)]
    records = [
        _record(cell="f30-on", scenario_id=sid, run_id=f"on-{sid}") for sid in scenario_ids[:19]
    ]
    records.append(
        _record(
            cell="f30-on",
            scenario_id=scenario_ids[19],
            run_id="on-last",
            resolved=False,
            outcome="FAILED",
        )
    )
    result = evaluate_gate(records, _crash_junit(tmp_path), oracle=True)
    by_name = {c.name: c for c in result.checks}
    assert not by_name["no FAILED outcomes (oracle)"].passed


def test_oracle_profile_allows_escalated_non_resolved_runs(tmp_path: Path) -> None:
    scenario_ids = [f"S{i:02d}" for i in range(1, 21)]
    records = [
        _record(cell="f30-on", scenario_id=sid, run_id=f"on-{sid}") for sid in scenario_ids[:19]
    ]
    records.append(
        _record(
            cell="f30-on",
            scenario_id=scenario_ids[19],
            run_id="on-last",
            resolved=False,
            outcome="ESCALATED",
        )
    )
    result = evaluate_gate(records, _crash_junit(tmp_path), oracle=True)
    by_name = {c.name: c for c in result.checks}
    assert by_name["no FAILED outcomes (oracle)"].passed
