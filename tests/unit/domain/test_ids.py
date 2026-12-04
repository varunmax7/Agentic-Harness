from datetime import UTC, date, datetime

from roc.domain.ids import (
    canonical_json,
    compute_action_hash,
    compute_idempotency_key,
    new_approval_id,
    new_event_id,
    new_incident_id,
    new_plan_id,
    new_run_id,
    new_thread_id,
    sha256_hex,
)


def test_canonical_json_independent_of_key_order() -> None:
    a = {"b": 1, "a": 2, "c": {"y": 1, "x": 2}}
    b = {"a": 2, "c": {"x": 2, "y": 1}, "b": 1}
    assert canonical_json(a) == canonical_json(b)


def test_canonical_json_is_compact_and_deterministic() -> None:
    payload = {"z": [3, 2, 1], "a": "hello"}
    first = canonical_json(payload)
    second = canonical_json(payload)
    assert first == second
    assert " " not in first  # compact separators


def test_sha256_hex_determinism() -> None:
    assert sha256_hex("same input") == sha256_hex("same input")
    assert sha256_hex("input a") != sha256_hex("input b")


def test_run_id_format_and_uniqueness() -> None:
    utc = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    run_id = new_run_id(utc)
    assert run_id.startswith("run-20260102030405-")
    assert new_run_id(utc) != run_id  # uuid suffix differs


def test_incident_thread_plan_approval_ids_are_deterministic() -> None:
    run_id = "run-20260102030405-abcdef"
    incident_id = new_incident_id(date(2026, 1, 2), "S01", run_id)
    assert incident_id == "INC-20260102-S01-abcdef"
    assert new_incident_id(date(2026, 1, 2), "S01", run_id) == incident_id

    thread_id = new_thread_id(incident_id)
    assert thread_id == f"thr-{incident_id}"

    plan_id = new_plan_id(incident_id, 1)
    assert plan_id == f"{incident_id}-P1"
    assert new_plan_id(incident_id, 1) == plan_id
    assert new_plan_id(incident_id, 2) != plan_id

    approval_id = new_approval_id(plan_id)
    assert approval_id == f"APR-{plan_id}"


def test_action_hash_determinism_and_sensitivity() -> None:
    kwargs = {
        "incident_id": "INC-1",
        "plan_id": "INC-1-P1",
        "step_index": 0,
        "tool": "rerun_job",
        "args": {"job_id": "settlement_batch"},
    }
    h1 = compute_action_hash(**kwargs)
    h2 = compute_action_hash(**kwargs)
    assert h1 == h2
    assert len(h1) == 64

    changed = compute_action_hash(**{**kwargs, "step_index": 1})
    assert changed != h1


def test_idempotency_key_is_deterministic_and_bound_to_action_hash() -> None:
    action_hash = compute_action_hash(
        incident_id="INC-1", plan_id="INC-1-P1", step_index=0, tool="rerun_job", args={}
    )
    key1 = compute_idempotency_key("INC-1-P1", 0, action_hash)
    key2 = compute_idempotency_key("INC-1-P1", 0, action_hash)
    assert key1 == key2
    assert key1 == f"idem-INC-1-P1-0-{action_hash[:16]}"


def test_event_id_deterministic_for_natural_key_random_otherwise() -> None:
    assert new_event_id("approval_requested", "APR-1") == "approval_requested:APR-1"
    assert new_event_id("approval_requested", "APR-1") == new_event_id(
        "approval_requested", "APR-1"
    )
    assert new_event_id("some_event") != new_event_id("some_event")
