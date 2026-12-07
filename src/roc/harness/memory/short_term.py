"""Short-term memory: the job sheet (§P7.2).

One entry per node run — what ran, what it concluded, and when in simulated time. It is the
agent's only view of its own history: nodes never see each other's return values, so without
this a re-planning attempt cannot tell that `verify` already failed once.

`node`/`status`/`key_facts`/`sim_time` are the four fields P7.2 asks for. The entry also keeps
the `ok` flag and `wall_ts` that P5's reports and timelines already read, and spells
`sim_time` as `sim_ts` for the same reason — `write_report`'s timeline and the P6 crash tests
index that key, and renaming it would change persisted checkpoints for no gain.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from roc.mockenv.clock import SimClock

# What each node is worth remembering for, read out of the dict it returned. Keeping this as
# data (not an if-chain per node) means a new node gets a job-sheet line by naming its fields.
KEY_FACTS: dict[str, Any] = {
    "evidence": lambda v: f"collected={len(v)}",
    "tool_errors": lambda v: f"tool_errors={len(v)}" if v else None,
    "hypotheses": lambda v: f"hypotheses={','.join(v)}" if v else None,
    "memory_hits": lambda v: f"memory_hits={len(v)}",
    "diagnosis": lambda v: (
        f"root_cause={v.get('root_cause')} confidence={v.get('confidence')}" if v else None
    ),
    "plan": lambda v: (
        f"plan={v.get('plan_id')} runbook={v.get('runbook_id')} steps={len(v.get('steps') or [])}"
        if v
        else None
    ),
    "validation": lambda v: f"plan_valid={v.get('ok')}" if v else None,
    "approval": lambda v: (
        f"approval={(v.get('decision') or {}).get('decision') or 'pending'}" if v else None
    ),
    "executed_actions": lambda v: f"writes={len(v)}" if v else None,
    "verification": lambda v: f"verified={v.get('passed')}" if v else None,
    "escalation": lambda v: f"escalated={v.get('reason')}" if v else None,
    "report": lambda v: f"outcome={v.get('outcome')}" if v else None,
}


def key_facts(out: dict[str, Any]) -> list[str]:
    """The short, deterministic facts a node's own output reveals — never model prose."""
    facts: list[str] = []
    for field, render in KEY_FACTS.items():
        if field not in out:
            continue
        fact = render(out[field])
        if fact:
            facts.append(str(fact))
    manifests = out.get("context_manifests") or {}
    for prompt_id, manifest in sorted(manifests.items()):
        facts.append(
            f"context[{prompt_id}]={manifest.get('total_tokens')}/{manifest.get('budget_tokens')}"
            + ("+dropped" if manifest.get("dropped") else "")
        )
    error = out.get("last_error")
    if error:
        facts.append(f"error={error.get('kind')}")
    return facts


def job_sheet_entry(name: str, out: dict[str, Any], clock: SimClock) -> dict[str, Any]:
    """One job-sheet entry, appended by the node wrapper on every node call (§9.7.3)."""
    return {
        "node": name,
        "status": out.get("status"),
        "ok": out.get("last_error") is None,
        "key_facts": key_facts(out),
        "sim_ts": clock.now().isoformat(),
        "wall_ts": datetime.now(UTC).isoformat(),
    }


def render_entry(entry: dict[str, Any]) -> str:
    facts = ", ".join(entry.get("key_facts") or []) or "-"
    return (
        f"{str(entry.get('sim_ts', ''))[:19]} {entry.get('node')}: "
        f"status={entry.get('status')} ok={entry.get('ok')} | {facts}"
    )


def _clip_chars(text: str, max_tokens: int, count_tokens: Any) -> str:
    """Binary-search a character cut that fits — the token-aware last resort.

    Used only when not even the newest single entry fits alongside the head and an elision
    marker: there is no structure left to drop, so this is the one place `compact` measures
    with `count_tokens` instead of assuming characters-per-token.
    """
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if count_tokens(text[:middle]) <= max_tokens:
            low = middle
        else:
            high = middle - 1
    return text[:low]


def compact(
    job_sheet: list[dict[str, Any]],
    max_tokens: int,
    count_tokens: Any = len,
) -> str:
    """Render the job sheet into at most `max_tokens` tokens, newest entries first to survive.

    Entries are dropped from the middle, never from the ends: the first entry says how the
    run started and the last ones say where it is now, and an elision marker keeps the gap
    visible so the model is never told a shortened history is the whole history. When the
    budget is too tight even for that (the head and the marker alone already overflow it),
    this degrades further to just the newest entry, clipped to fit.
    """
    if max_tokens <= 0 or not job_sheet:
        return "(no prior node activity)"

    lines = [render_entry(entry) for entry in job_sheet]
    if count_tokens("\n".join(lines)) <= max_tokens:
        return "\n".join(lines)

    head, tail = lines[:1], lines[1:]
    kept: list[str] = []
    for line in reversed(tail):
        candidate = [*head, f"… {len(tail) - len(kept) - 1} earlier entries elided …", line, *kept]
        if count_tokens("\n".join(candidate)) > max_tokens:
            break
        kept.insert(0, line)

    if not kept:
        return _clip_chars(lines[-1], max_tokens, count_tokens)
    return "\n".join(
        [*head, f"… {len(tail) - len(kept)} earlier entries elided …", *kept]
        if len(kept) < len(tail)
        else [*head, *kept]
    )
