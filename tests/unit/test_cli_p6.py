"""P6's operator surface: the kill switch, the approvals views, and the resume/state guards."""

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from roc.cli import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def var_dir(tmp_path: Path, monkeypatch: Any) -> Path:
    """Point every command at a per-test var dir, so nothing touches the real one."""
    monkeypatch.setenv("ROC_VAR_DIR", str(tmp_path))
    monkeypatch.setenv("ROC_LLM_MODE", "oracle")
    return tmp_path


def _audit_event_types(var_dir: Path) -> list[str]:
    conn = sqlite3.connect(var_dir / "harness.db")
    conn.row_factory = sqlite3.Row
    try:
        return [r["event_type"] for r in conn.execute("SELECT event_type FROM audit_events")]
    finally:
        conn.close()


# ----------------------------------------------------------------- the kill switch (P6.5)


def test_halt_writes_the_switch_with_its_reason_and_audits_it(var_dir: Path) -> None:
    result = runner.invoke(app, ["halt", "--reason", "pipeline looks wrong"])
    assert result.exit_code == 0, result.output

    halt_file = var_dir / "HALT"
    assert halt_file.exists()
    assert "pipeline looks wrong" in halt_file.read_text()
    assert "halted" in _audit_event_types(var_dir)


def test_unhalt_clears_the_switch_and_audits_it(var_dir: Path) -> None:
    runner.invoke(app, ["halt", "--reason", "drill"])
    result = runner.invoke(app, ["unhalt"])
    assert result.exit_code == 0, result.output

    assert not (var_dir / "HALT").exists()
    assert "unhalted" in _audit_event_types(var_dir)


def test_unhalt_is_safe_when_nothing_was_halted(var_dir: Path) -> None:
    result = runner.invoke(app, ["unhalt"])
    assert result.exit_code == 0, result.output
    assert "no HALT file was set" in result.output


def test_halt_requires_a_reason() -> None:
    result = runner.invoke(app, ["halt"])
    assert result.exit_code != 0, "a kill switch with no recorded reason is not auditable"


def test_a_halted_run_escalates_without_writing(var_dir: Path) -> None:
    """I13 end to end through the operator's own commands, which is X05's CLI proof."""
    runner.invoke(app, ["halt", "--reason", "X05 drill"])
    result = runner.invoke(app, ["run", "--scenario", "X05", "--approver", "auto"])

    assert result.exit_code == 0, result.output
    assert "ESCALATED" in result.output
    assert "Halted" in result.output

    worlds = list(var_dir.glob("runs/*/world.db"))
    assert worlds, "the run created a world"
    conn = sqlite3.connect(worlds[0])
    try:
        assert conn.execute("SELECT COUNT(*) AS n FROM side_effects").fetchone()[0] == 0
    finally:
        conn.close()


# --------------------------------------------------------------- approvals views (P6.2)


def test_approvals_list_is_empty_before_anything_runs() -> None:
    result = runner.invoke(app, ["approvals", "list"])
    assert result.exit_code == 0, result.output
    assert "(none)" in result.output


def test_approvals_list_shows_the_full_id_and_the_command_to_decide_it(var_dir: Path) -> None:
    """An operator has to copy the id into `roc approve`, so it must not be abbreviated."""
    run = runner.invoke(app, ["run", "--scenario", "S01", "--approver", "human"])
    assert run.exit_code == 0, run.output

    result = runner.invoke(app, ["approvals", "list", "--pending"])
    assert result.exit_code == 0, result.output
    assert "pending" in result.output
    # the whole id has to appear on one unbroken line, or it cannot be pasted
    approval_id = _pending_approval_id(var_dir)
    assert f"uv run roc approve {approval_id} --by <you>" in result.output


def _pending_approval_id(var_dir: Path) -> str:
    conn = sqlite3.connect(var_dir / "harness.db")
    try:
        return str(conn.execute("SELECT approval_id FROM approvals").fetchone()[0])
    finally:
        conn.close()


def test_approvals_show_renders_the_card_for_a_known_approval(var_dir: Path) -> None:
    runner.invoke(app, ["run", "--scenario", "S01", "--approver", "human"])
    approval_id = _pending_approval_id(var_dir)

    result = runner.invoke(app, ["approvals", "show", approval_id])
    assert result.exit_code == 0, result.output
    assert "write actions" in result.output
    assert "Rollback" in result.output


def test_approvals_show_rejects_an_unknown_id() -> None:
    runner.invoke(app, ["unhalt"])  # creates harness.db
    result = runner.invoke(app, ["approvals", "show", "APR-nope"])
    assert result.exit_code == 1
    assert "no such approval" in result.output


# ------------------------------------------------------------------ resume guards (P6.3)


def test_resume_reports_an_unknown_thread_rather_than_crashing() -> None:
    runner.invoke(app, ["unhalt"])  # creates harness.db
    result = runner.invoke(app, ["resume", "thr-nope"])
    assert result.exit_code == 1
    assert "no run recorded" in result.output


def test_state_show_reports_an_unknown_thread_rather_than_crashing() -> None:
    runner.invoke(app, ["unhalt"])
    result = runner.invoke(app, ["state", "show", "thr-nope"])
    assert result.exit_code == 1
    assert "no run recorded" in result.output


def test_history_lists_a_checkpoint_for_every_node_of_a_finished_run() -> None:
    run = runner.invoke(app, ["run", "--scenario", "S01", "--approver", "auto"])
    assert run.exit_code == 0, run.output
    thread_id = next(
        line.split("=", 1)[1].strip()
        for line in run.output.splitlines()
        if line.startswith("thread_id=")
    )

    result = runner.invoke(app, ["history", thread_id])
    assert result.exit_code == 0, result.output
    for node in ("intake", "diagnose", "approval_gate", "execute", "verify", "write_report"):
        assert node in result.output, f"{node} has no checkpoint"
