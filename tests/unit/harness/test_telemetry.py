import json
from datetime import UTC, datetime

from roc.domain.run import RunConfig
from roc.harness import telemetry
from roc.settings import RocSettings


def make_run_cfg(**overrides) -> RunConfig:
    defaults = dict(
        run_id="run-1",
        thread_id="thr-1",
        incident_id="INC-1",
        scenario_id="S01",
        fault_profile="none",
        healing=False,
        prompt_set="v1",
        approver="auto",
        seed=42,
        llm_mode="mock",
        config_hash="deadbeef",
        git_sha="abc123",
        created_at=datetime.now(UTC),
    )
    defaults.update(overrides)
    return RunConfig(**defaults)


def test_off_mode_writes_no_trace_file(tmp_path):
    settings = RocSettings(var_dir=tmp_path, tracing="off")
    telemetry.init_tracing(settings)
    with telemetry.span("node.intake", **{"roc.node": "intake"}):
        pass
    telemetry.flush()
    assert not (tmp_path / "traces").exists()


def test_jsonl_mode_writes_root_and_child_spans(tmp_path):
    settings = RocSettings(var_dir=tmp_path, tracing="jsonl")
    telemetry.init_tracing(settings)
    run_cfg = make_run_cfg()
    with telemetry.run_span(run_cfg), telemetry.span("node.intake", **{"roc.node": "intake"}):
        pass
    telemetry.flush()

    trace_file = tmp_path / "traces" / f"{run_cfg.run_id}.jsonl"
    assert trace_file.exists()
    events = [json.loads(line) for line in trace_file.read_text().splitlines()]
    names = {e["name"] for e in events}
    assert "incident.run" in names
    assert "node.intake" in names

    root = next(e for e in events if e["name"] == "incident.run")
    assert root["attributes"]["roc.run_id"] == "run-1"
    assert root["attributes"]["roc.thread_id"] == "thr-1"
    assert root["attributes"]["roc.scenario_id"] == "S01"

    child = next(e for e in events if e["name"] == "node.intake")
    assert child["attributes"]["roc.run_id"] == "run-1"
    assert child["attributes"]["roc.node"] == "intake"


def test_jsonl_mode_appends_across_runner_invocations(tmp_path):
    settings = RocSettings(var_dir=tmp_path, tracing="jsonl")
    telemetry.init_tracing(settings)
    run_cfg = make_run_cfg()

    with telemetry.run_span(run_cfg):
        pass
    telemetry.flush()

    with telemetry.run_span(run_cfg):
        pass
    telemetry.flush()

    trace_file = tmp_path / "traces" / f"{run_cfg.run_id}.jsonl"
    events = [json.loads(line) for line in trace_file.read_text().splitlines()]
    assert len([e for e in events if e["name"] == "incident.run"]) == 2


def test_flush_without_init_does_not_raise():
    telemetry._provider = None
    telemetry.flush()
