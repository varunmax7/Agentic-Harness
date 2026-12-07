"""Short-term memory: the job sheet (§P7.2)."""

import sqlite3
from datetime import UTC, datetime

from roc.harness.memory.short_term import compact, job_sheet_entry, key_facts, render_entry
from roc.mockenv.clock import SimClock


def _clock() -> SimClock:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.executescript(
        "CREATE TABLE sim_clock (id INTEGER PRIMARY KEY CHECK (id = 1), now TEXT NOT NULL);"
    )
    return SimClock.init(conn, datetime(2026, 12, 2, 0, 0, 0, tzinfo=UTC))


def test_key_facts_summarizes_evidence_and_diagnosis():
    out = {
        "evidence": [{"evidence_id": "E1"}, {"evidence_id": "E2"}],
        "diagnosis": {"root_cause": "LATE_INPUT_FILE", "confidence": 0.9},
    }
    facts = key_facts(out)
    assert "collected=2" in facts
    assert "root_cause=LATE_INPUT_FILE confidence=0.9" in facts


def test_key_facts_includes_an_error_when_present():
    out = {"last_error": {"kind": "BudgetExceeded"}}
    assert "error=BudgetExceeded" in key_facts(out)


def test_key_facts_includes_context_manifests_when_present():
    out = {
        "context_manifests": {
            "diagnose": {"total_tokens": 100, "budget_tokens": 6000, "dropped": []}
        }
    }
    facts = key_facts(out)
    assert any("context[diagnose]=100/6000" in f for f in facts)


def test_key_facts_flags_a_dropped_section():
    out = {
        "context_manifests": {
            "plan": {"total_tokens": 10, "budget_tokens": 10, "dropped": ["memory_hints"]}
        }
    }
    facts = key_facts(out)
    assert any("+dropped" in f for f in facts)


def test_key_facts_skips_fields_with_no_signal():
    assert key_facts({"tool_errors": []}) == []
    assert key_facts({"escalation": None}) == []


def test_job_sheet_entry_has_the_p72_shape():
    clock = _clock()
    entry = job_sheet_entry("diagnose", {"status": "DIAGNOSING", "diagnosis": None}, clock)
    assert entry["node"] == "diagnose"
    assert entry["ok"] is True
    assert "sim_ts" in entry and "wall_ts" in entry
    assert entry["key_facts"] == []


def test_job_sheet_entry_marks_not_ok_on_an_error():
    clock = _clock()
    out = {"status": "FAILED", "last_error": {"kind": "BudgetExceeded", "message": "nope"}}
    entry = job_sheet_entry("plan", out, clock)
    assert entry["ok"] is False
    assert "error=BudgetExceeded" in entry["key_facts"]


def test_render_entry_includes_node_status_and_facts():
    entry = {
        "node": "diagnose",
        "status": "DIAGNOSING",
        "ok": True,
        "key_facts": ["collected=2"],
        "sim_ts": "2026-12-02T00:00:00+05:30",
    }
    text = render_entry(entry)
    assert "diagnose" in text and "status=DIAGNOSING" in text and "collected=2" in text


# -------------------------------------------------------------------------------- compact


def entry(node: str, sim_ts: str = "2026-12-02T00:00:00+05:30") -> dict:
    return {"node": node, "status": "TRIAGING", "ok": True, "key_facts": [], "sim_ts": sim_ts}


def test_compact_with_no_entries_says_so():
    assert compact([], 100) == "(no prior node activity)"


def test_compact_returns_everything_when_it_already_fits():
    sheet = [entry("intake"), entry("gather_evidence")]
    text = compact(sheet, 1000)
    assert "intake" in text and "gather_evidence" in text


def test_compact_keeps_the_first_and_the_newest_entries():
    sheet = [entry(f"node{i}") for i in range(20)]
    one_line = len(render_entry(sheet[0]))
    budget = one_line * 3  # room for the head, the newest entry and the elision marker
    text = compact(sheet, budget, count_tokens=len)
    assert "node0" in text  # how the run started
    assert "node19" in text  # where it is now
    assert "elided" in text


def test_compact_never_exceeds_the_budget_when_a_fit_exists():
    sheet = [entry(f"node{i}") for i in range(30)]
    for budget in (50, 100, 300, 2000):
        text = compact(sheet, budget, count_tokens=len)
        assert len(text) <= budget or len(sheet) <= 1


def test_compact_degrades_to_just_the_newest_entry_clipped_when_nothing_else_fits():
    sheet = [entry(f"node{i}") for i in range(20)]
    text = compact(sheet, 10, count_tokens=len)
    assert len(text) <= 10
    assert "node0" not in text  # not even the head fits alongside the newest entry


def test_compact_never_exceeds_the_budget_even_in_the_fully_degraded_case():
    sheet = [entry("a-very-long-node-name-that-is-long")]
    text = compact(sheet, 5, count_tokens=len)
    assert len(text) <= 5
