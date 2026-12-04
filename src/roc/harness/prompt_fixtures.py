"""Fixture variable builders for prompt rendering and testing (§P4.5).

These are *not* the real evidence-gathering/context pipeline — that is P5's
``gather_evidence`` node and P7's context digest builder. This module is a minimal,
deterministic stand-in that lets P4 render and validate every v1 prompt against every
scenario before the graph exists. P5/P7 should replace callers of this module, not extend it.
"""

import json
from datetime import date
from pathlib import Path
from typing import Any

from roc.domain.enums import RootCause
from roc.domain.evidence import Evidence
from roc.harness.oracle import OracleError, oracle_diagnose
from roc.knowledge.runbooks import Runbook
from roc.knowledge.scenarios import ScenarioSpec
from roc.mockenv.registry import REGISTRY, call_tool
from roc.mockenv.world import World

TAXONOMY_DESCRIPTIONS: dict[RootCause, str] = {
    RootCause.LATE_INPUT_FILE: "an expected exchange file has not arrived by its expected time",
    RootCause.CORRUPT_INPUT_FILE: "an exchange file arrived but failed its checksum",
    RootCause.DISK_FULL: "a batch host's disk usage is at or above 90%",
    RootCause.DB_POOL_EXHAUSTED: "a database connection pool is wedged at capacity",
    RootCause.DB_LOCK_CONTENTION: "a database session is blocking others (lock timeout/deadlock)",
    RootCause.UPSTREAM_FAILURE: "an upstream job failed or did not run, blocking a downstream job",
    RootCause.STALE_REFERENCE_DATA: "fx_rates or security_master was not refreshed for the date",
    RootCause.CERT_EXPIRED: "a TLS client or upload certificate has expired",
    RootCause.POISON_MESSAGE: "a queue's head message cannot be deserialized and keeps retrying",
    RootCause.BAD_CONFIG_CHANGE: "a recent configuration change broke the job",
    RootCause.OUT_OF_MEMORY: "a job was OOM-killed while processing an oversized chunk",
    RootCause.SCHEDULER_MISFIRE: "the scheduler missed a job's trigger window",
    RootCause.UNKNOWN: "none of the above fits the symptoms",
}

TAXONOMY = "\n".join(f"- {rc.value}: {desc}" for rc, desc in TAXONOMY_DESCRIPTIONS.items())


def _summarize(tool: str, result: dict[str, Any]) -> str:
    return f"{tool} -> {json.dumps(result, sort_keys=True)}"[:300]


def build_base_evidence(scenario: ScenarioSpec, run_dir: Path) -> list[Evidence]:
    """A deterministic base sweep plus the scenario's oracle probes (§9.2.1's base_sweep,
    without the real gather_evidence node's retry/fault handling)."""
    business_date = date.fromisoformat(str(scenario.alert.business_date))
    world = World.create(run_dir, scenario, business_date=business_date)
    evidence: list[Evidence] = []

    base_calls: list[tuple[str, dict[str, Any]]] = [
        ("get_job_status", {"job_id": scenario.alert.job_id, "business_date": str(business_date)}),
        ("fetch_logs", {"job_id": scenario.alert.job_id}),
        (
            "get_dependency_status",
            {"job_id": scenario.alert.job_id, "business_date": str(business_date)},
        ),
        ("get_recent_changes", {"hours": 12}),
    ]
    for tool, args in base_calls:
        result = call_tool(world, tool, args)
        evidence.append(
            Evidence(
                evidence_id=f"E{len(evidence) + 1}",
                tool=tool,
                args=args,
                ok=True,
                summary=_summarize(tool, result),
                data=result,
                digest=None,
                attempts=1,
                collected_at_sim=world.clock.now(),
            )
        )
    for probe in scenario.oracle.probes:
        result = call_tool(world, probe.tool, probe.args)
        evidence.append(
            Evidence(
                evidence_id=f"E{len(evidence) + 1}",
                tool=probe.tool,
                args=probe.args,
                ok=True,
                summary=_summarize(probe.tool, result),
                data=result,
                digest=None,
                attempts=1,
                collected_at_sim=world.clock.now(),
            )
        )
    world.close()
    return evidence


def evidence_digest(evidence: list[Evidence]) -> str:
    return "\n".join(f"{e.evidence_id}: {e.summary}" for e in evidence) or "(no evidence collected)"


def read_tool_catalog() -> str:
    lines = []
    for name, spec in sorted(REGISTRY.items()):
        if spec.kind.value != "READ":
            continue
        args = ", ".join(spec.args_model.model_fields)
        note = "required for diagnosis" if spec.required_for_diagnosis else "optional probe"
        lines.append(f"{name}({args}) — {note}")
    return "\n".join(lines)


def candidate_runbooks_text(scenario: ScenarioSpec, runbooks: dict[str, Runbook]) -> str:
    chosen: list[Runbook] = []
    if scenario.ground_truth is not None:
        chosen = [runbooks[scenario.ground_truth.runbook_id]]
    others = [rb for rid, rb in sorted(runbooks.items()) if not chosen or rb.id != chosen[0].id][:2]
    blocks = [
        f"--- {rb.id}: {rb.title} (root_cause={rb.root_cause.value}) ---\n{rb.body}"
        for rb in [*chosen, *others]
    ]
    return "\n\n".join(blocks)


def build_fixture_variables(
    prompt_id: str, scenario: ScenarioSpec, run_dir: Path, runbooks: dict[str, Runbook]
) -> dict[str, Any]:
    alert = scenario.alert.model_dump(mode="json")
    evidence = build_base_evidence(scenario, run_dir)
    digest = evidence_digest(evidence)

    if prompt_id == "triage":
        return {
            "alert": alert,
            "evidence_digest": digest,
            "read_tool_catalog": read_tool_catalog(),
            "taxonomy": TAXONOMY,
        }
    if prompt_id == "diagnose":
        return {
            "alert": alert,
            "evidence_digest": digest,
            "memory_hints": "(no past incidents recalled)",
            "job_sheet": "(no prior node activity)",
            "taxonomy": TAXONOMY,
            "feedback": "(none)",
        }
    if prompt_id == "plan":
        try:
            diagnosis = oracle_diagnose(scenario, evidence).model_dump(mode="json")
        except OracleError:
            diagnosis = {}
        return {
            "alert": alert,
            "diagnosis": diagnosis,
            "candidate_runbooks": candidate_runbooks_text(scenario, runbooks),
            "evidence_digest": digest,
            "feedback": "(none)",
        }
    if prompt_id == "report":
        diagnosis = oracle_diagnose(scenario, evidence).model_dump(mode="json")
        facts: dict[str, Any] = {
            "alert": alert,
            "timeline": [],
            "actions": [],
            "approvals": [],
            "verification": None,
            "escalation": None,
        }
        return {"facts": facts, "diagnosis": diagnosis}
    raise ValueError(f"unknown prompt id: {prompt_id!r}")
