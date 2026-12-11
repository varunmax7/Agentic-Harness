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


def test_root_span_carries_the_eval_cell_when_there_is_one(tmp_path):
    """§9.12.5's first screenshot filters the trace list by `roc.cell` — so an eval run's root
    span has to carry it, and an interactive run's (cell=None) has to leave it unset rather
    than claim some placeholder cell."""
    settings = RocSettings(var_dir=tmp_path, tracing="jsonl")
    telemetry.init_tracing(settings)

    with telemetry.run_span(make_run_cfg(run_id="run-eval", cell="f30-on", run_set_id="rs-1")):
        pass
    with telemetry.run_span(make_run_cfg(run_id="run-interactive")):
        pass
    telemetry.flush()

    def root_attrs(run_id):
        path = tmp_path / "traces" / f"{run_id}.jsonl"
        events = [json.loads(line) for line in path.read_text().splitlines()]
        return next(e for e in events if e["name"] == "incident.run")["attributes"]

    assert root_attrs("run-eval")["roc.cell"] == "f30-on"
    assert root_attrs("run-eval")["roc.run_set_id"] == "rs-1"
    assert "roc.cell" not in root_attrs("run-interactive")
    assert "roc.run_set_id" not in root_attrs("run-interactive")


def test_annotate_sets_attributes_on_the_enclosing_span(tmp_path):
    """How an audit event whose §9.12.2 carrier is a span the emitter doesn't hold (the
    `escalated` event, on `node.escalate`) gets its `roc.event_id`."""
    telemetry.init_tracing(RocSettings(var_dir=tmp_path, tracing="jsonl"))
    run_cfg = make_run_cfg()

    with telemetry.run_span(run_cfg), telemetry.span("node.escalate", **{"roc.node": "escalate"}):
        telemetry.annotate(**{"roc.event_id": "evt-escalated", "roc.ignored": None})
        telemetry.add_event("ESCALATED", reason="APPROVAL_REJECTED")
    telemetry.flush()

    events = [
        json.loads(line)
        for line in (tmp_path / "traces" / f"{run_cfg.run_id}.jsonl").read_text().splitlines()
    ]
    node_span = next(e for e in events if e["name"] == "node.escalate")
    assert node_span["attributes"]["roc.event_id"] == "evt-escalated"
    assert "roc.ignored" not in node_span["attributes"]
    assert [(ev["name"], ev["attributes"]) for ev in node_span["events"]] == [
        ("ESCALATED", {"reason": "APPROVAL_REJECTED"})
    ]


def test_annotate_and_add_event_outside_a_span_are_no_ops(tmp_path):
    telemetry.init_tracing(RocSettings(var_dir=tmp_path, tracing="jsonl"))
    telemetry.annotate(**{"roc.event_id": "nowhere"})
    telemetry.add_event("RETRY", target="tool:fetch_logs")
    telemetry.flush()
    assert not (tmp_path / "traces").exists(), "no span was started, so nothing may be written"


def test_flush_without_init_does_not_raise():
    telemetry._provider = None
    telemetry.flush()
