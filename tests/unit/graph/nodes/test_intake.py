from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from roc.domain.ids import new_incident_id, new_run_id, new_thread_id
from roc.domain.run import RunConfig
from roc.graph.deps import build_deps
from roc.graph.nodes.intake import intake
from roc.harness.errors import InvalidAlert


def _run_cfg(scenario_id: str = "S01") -> RunConfig:
    run_id = new_run_id()
    incident_id = new_incident_id(date(2026, 12, 2), scenario_id, run_id)
    return RunConfig(
        run_id=run_id,
        thread_id=new_thread_id(incident_id),
        incident_id=incident_id,
        scenario_id=scenario_id,
        fault_profile="none",
        healing=True,
        prompt_set="v1",
        approver="auto",
        seed=1,
        llm_mode="mock",
        config_hash="test",
        git_sha="test",
        created_at=datetime.now(UTC),
    )


@pytest.fixture
def deps(tmp_path: Path) -> Any:
    d = build_deps(_run_cfg(), var_dir=tmp_path)
    yield d
    d.close()


def test_intake_sets_identity_budget_and_prompt_versions(deps: Any) -> None:
    alert = deps.scenario.alert.model_dump(mode="json")
    out = intake({"alert": alert, "status": "OPEN"}, deps)

    assert out["run_id"] == deps.run_cfg.run_id
    assert out["thread_id"] == deps.run_cfg.thread_id
    assert out["incident_id"] == deps.run_cfg.incident_id
    assert out["scenario_id"] == deps.run_cfg.scenario_id
    assert out["alert"]["job_id"] == alert["job_id"]
    assert out["budget"] == {
        "llm_calls": 0,
        "tool_calls": 0,
        "tokens_in": 0,
        "tokens_out": 0,
        "cost_usd": 0.0,
    }
    assert out["prompt_versions"] == {}


def test_intake_inserts_incidents_row(deps: Any) -> None:
    alert = deps.scenario.alert.model_dump(mode="json")
    intake({"alert": alert, "status": "OPEN"}, deps)

    row = deps.conn.execute(
        "SELECT incident_id, thread_id, scenario_id, status FROM incidents WHERE incident_id = ?",
        (deps.run_cfg.incident_id,),
    ).fetchone()
    assert row is not None
    assert row["status"] == "OPEN"
    assert row["scenario_id"] == deps.run_cfg.scenario_id


def test_intake_is_idempotent_on_the_incidents_row(deps: Any) -> None:
    alert = deps.scenario.alert.model_dump(mode="json")
    intake({"alert": alert, "status": "OPEN"}, deps)
    intake({"alert": alert, "status": "OPEN"}, deps)  # e.g. after a crash-resume replay

    count = deps.conn.execute(
        "SELECT COUNT(*) AS n FROM incidents WHERE incident_id = ?", (deps.run_cfg.incident_id,)
    ).fetchone()["n"]
    assert count == 1


def test_intake_emits_alert_received_audit_event(deps: Any) -> None:
    alert = deps.scenario.alert.model_dump(mode="json")
    intake({"alert": alert, "status": "OPEN"}, deps)

    row = deps.conn.execute(
        "SELECT event_type, actor FROM audit_events WHERE event_type = 'alert_received'"
    ).fetchone()
    assert row is not None
    assert row["actor"] == "system"


def test_intake_rejects_an_invalid_alert() -> None:
    from unittest.mock import MagicMock

    fake_deps = MagicMock()
    with pytest.raises(InvalidAlert):
        intake({"alert": {"not": "a real alert"}, "status": "OPEN"}, fake_deps)


def test_intake_rejects_a_missing_alert() -> None:
    from unittest.mock import MagicMock

    fake_deps = MagicMock()
    with pytest.raises(InvalidAlert):
        intake({"status": "OPEN"}, fake_deps)
