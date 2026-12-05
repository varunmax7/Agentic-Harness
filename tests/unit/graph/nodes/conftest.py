"""Shared fixtures for the node tests: one real `HarnessDeps` per test, in a temp var dir."""

from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from roc.domain.approval import ApprovalDecision, ApprovalRequest
from roc.domain.diagnosis import Affected, Diagnosis
from roc.domain.enums import RootCause
from roc.domain.ids import new_incident_id, new_run_id, new_thread_id
from roc.domain.plan import RemediationPlan
from roc.domain.run import RunConfig
from roc.graph.deps import HarnessDeps, build_deps
from roc.harness.approvals import build_request
from roc.harness.context import RunCtx


def run_cfg_for(
    scenario_id: str,
    *,
    llm_mode: str = "oracle",
    approver: str = "auto",
    business_date: date = date(2026, 12, 2),
) -> RunConfig:
    run_id = new_run_id()
    incident_id = new_incident_id(business_date, scenario_id, run_id)
    return RunConfig(
        run_id=run_id,
        thread_id=new_thread_id(incident_id),
        incident_id=incident_id,
        scenario_id=scenario_id,
        fault_profile="none",
        healing=True,
        prompt_set="v1",
        approver=approver,  # type: ignore[arg-type]
        seed=1,
        llm_mode=llm_mode,  # type: ignore[arg-type]
        config_hash="test",
        git_sha="test",
        created_at=datetime.now(UTC),
    )


@pytest.fixture
def deps(tmp_path: Path) -> Iterator[HarnessDeps]:
    built = build_deps(run_cfg_for("S01"), var_dir=tmp_path)
    yield built
    built.close()


def evidence_entry(
    evidence_id: str, tool: str, data: dict[str, Any], args: Any = None
) -> dict[str, Any]:
    return {
        "evidence_id": evidence_id,
        "tool": tool,
        "args": args or {},
        "ok": True,
        "summary": f"{tool} -> {data}"[:300],
        "data": data,
        "digest": None,
        "attempts": 1,
        "collected_at_sim": "2026-12-02T00:00:00+05:30",
    }


def diagnosed_state(deps: HarnessDeps) -> dict[str, Any]:
    """S01's state as of `plan`: identity set, diagnosed, with the probe evidence collected."""
    return {
        "alert": deps.scenario.alert.model_dump(mode="json"),
        "status": "PLANNING",
        "run_id": deps.run_cfg.run_id,
        "incident_id": deps.run_cfg.incident_id,
        "thread_id": deps.run_cfg.thread_id,
        "scenario_id": deps.run_cfg.scenario_id,
        "diagnosis": Diagnosis(
            root_cause=RootCause.LATE_INPUT_FILE,
            summary="late NSE obligation file",
            evidence_refs=["E1"],
            affected=Affected(job_id="settlement_batch", source="nse", file_type="obligation"),
            confidence=0.9,
        ).model_dump(mode="json"),
        "evidence": [
            evidence_entry("E1", "get_job_status", {"status": "FAILED"}),
            evidence_entry(
                "E2",
                "check_file_arrival",
                {"present": True, "checksum_ok": True},
                {"source": "nse", "file_type": "obligation", "business_date": "2026-12-02"},
            ),
        ],
        "feedback": [],
        "plan_attempt": 0,
        "memory_hits": [],
        "job_sheet": [],
        "executed_actions": [],
        "healing_events": [],
        "budget": {
            "llm_calls": 0,
            "tool_calls": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "cost_usd": 0.0,
        },
        "prompt_versions": {},
    }


def record_decision_for(
    deps: HarnessDeps, state: dict[str, Any], verdict: str = "approved"
) -> ApprovalRequest:
    """Request and decide the plan's approval directly in the `approvals` table.

    `approval_gate` consults the table before it pauses (I9), so with a decision already
    recorded the node runs to completion without an `interrupt()` — which is what lets the
    node be exercised outside a LangGraph runnable context.
    """
    plan = RemediationPlan.model_validate(state["plan"])
    diagnosis = state.get("diagnosis") or {}
    request = build_request(
        {
            **state,
            "diagnosis_summary": diagnosis.get("summary", ""),
            "evidence_refs": diagnosis.get("evidence_refs", []),
        },
        plan,
    )
    ctx = RunCtx(
        run_id=deps.run_cfg.run_id,
        thread_id=deps.run_cfg.thread_id,
        incident_id=deps.run_cfg.incident_id,
        plan_id=plan.plan_id,
        approval_id=request.approval_id,
        runbook_id=plan.runbook_id,
        state=state,
    )
    deps.approvals.ensure_requested(request, ctx)
    deps.approvals.record_decision(
        ApprovalDecision(
            approval_id=request.approval_id,
            decision=verdict,  # type: ignore[arg-type]
            approver="sim-reviewer@eval",
            comment="recorded by the test before the node runs",
            decided_at=datetime.now(UTC),
        ),
        ctx,
    )
    return request
