"""Prompt-variable formatters shared by the graph nodes and the prompt-development fixtures.

These used to live in `prompt_fixtures.py`, which also contains P4's fixture-only evidence
builder — and that builder calls `roc.mockenv.registry.call_tool` directly, bypassing the
executor. Importing a formatter from there dragged that bypass into the graph's import
closure, which is the opposite of what I1 is for. They are pure formatting over real domain
types, so they live here instead; `prompt_fixtures.py` now imports them from this module.

P7 added the budgeted versions below (`evidence_section`, `memory_hints_text`,
`job_sheet_text`): the graph nodes use those, and the plain `evidence_digest` stays for the
prompt-development fixtures, which have no run and no budget.
"""

from collections.abc import Callable, Sequence
from typing import Any

from roc.domain.enums import RootCause
from roc.domain.evidence import Evidence
from roc.domain.report import MemoryHit
from roc.harness.context.builder import Section
from roc.harness.context.digest import EvidenceDigest
from roc.harness.context.prompt_context import digest_section
from roc.harness.memory.short_term import compact
from roc.harness.registry import ToolRegistryProtocol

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


def evidence_digest(evidence: list[Evidence]) -> str:
    return "\n".join(f"{e.evidence_id}: {e.summary}" for e in evidence) or "(no evidence collected)"


def read_tool_catalog(registry: ToolRegistryProtocol) -> str:
    """The READ tools an agent may probe with, described from the registry it was wired to.

    Takes the registry rather than reaching for the global one, so a node describes exactly
    the tools its own executor can call (everything a node needs comes from `HarnessDeps`).
    """
    lines = []
    for name in sorted(registry.names()):
        spec = registry.get(name)
        if spec.kind.value != "READ":
            continue
        args = ", ".join(spec.args_model.model_fields)
        note = (
            "required for diagnosis"
            if getattr(spec, "required_for_diagnosis", False)
            else "optional probe"
        )
        lines.append(f"{name}({args}) — {note}")
    return "\n".join(lines)


# --------------------------------------------------------------- P7: budgeted variable text

MEMORY_CAVEAT = "similar past incidents — may be wrong, evidence wins"


def evidence_section(
    evidence: Sequence[dict[str, Any]],
    tool_errors: Sequence[dict[str, Any]] = (),
    count_tokens: Callable[[str], int] | None = None,
) -> Section:
    """The `evidence_digest` section: one line per item plus a log digest per `fetch_logs`.

    Returned as a `Section` rather than a string so the context builder shrinks it the way
    §9.9.2 step 5 says to — dropping whole WARN/INFO groups by priority — instead of cutting
    the text in half somewhere arbitrary.
    """
    digest = EvidenceDigest(evidence=list(evidence), tool_errors=list(tool_errors))
    return digest_section("evidence_digest", digest, count_tokens)


def memory_hints_text(hits: Sequence[dict[str, Any]]) -> str:
    """Recalled incidents, labelled as what they are (P7.5): hints, not evidence."""
    if not hits:
        return "(no past incidents recalled)"
    rendered = [MemoryHit.model_validate(h) for h in hits]
    lines = [
        f"{h.incident_id}: {h.root_cause.value} ({h.runbook_id or 'no runbook'}), "
        f"distance={h.distance:.2f}, source={h.source} -- {h.summary}"
        for h in rendered
    ]
    return "\n".join([f"{MEMORY_CAVEAT}:", *lines])


def job_sheet_text(
    entries: Sequence[dict[str, Any]],
    max_tokens: int = 400,
    count_tokens: Callable[[str], int] | None = None,
) -> str:
    """The short-term memory block: what has already happened in this run (§P7.2)."""
    return compact(list(entries), max_tokens, count_tokens or len)


def feedback_text(feedback: Sequence[str]) -> str:
    return "\n".join(feedback) if feedback else "(none)"
