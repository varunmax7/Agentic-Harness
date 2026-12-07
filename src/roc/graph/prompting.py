"""How a node turns state into prompt variables (§9.9.3 step 5, P7.4).

Two small helpers, shared by the four LLM-calling nodes so the context budget is applied the
same way everywhere and so each node's own body stays about its own job:

* `counter(deps)` — the run's token counter (the gateway's, so I1 keeps `litellm` inside the
  gateway modules), or `len` when no context builder is wired.
* `build_variables(...)` — fit the sections into the prompt's budget and return
  `(variables, manifest)`. With no context builder it degrades to the un-budgeted text, which
  is what keeps a hand-built `HarnessDeps` in a unit test usable.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from roc.harness.context.builder import Section

if TYPE_CHECKING:  # pragma: no cover - typing only (deps imports this module's callers)
    from roc.graph.deps import HarnessDeps
    from roc.graph.state import IncidentState


def counter(deps: HarnessDeps) -> Callable[[str], int]:
    if deps.context is not None and deps.context.count_tokens is not None:
        return deps.context.count_tokens
    return len


def build_variables(
    deps: HarnessDeps,
    prompt_id: str,
    version: str,
    parts: Mapping[str, str | Section],
    *,
    raw: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """`(variables, manifest)`; `manifest` is `None` when nothing budgeted the context."""
    if deps.context is None:
        variables: dict[str, Any] = {}
        for name, part in parts.items():
            if raw is not None and name in raw:
                variables[name] = raw[name]
                continue
            variables[name] = part.text if isinstance(part, Section) else part
        return variables, None
    return deps.context.variables(prompt_id, version, parts, raw=raw)


def manifests(
    state: IncidentState, prompt_id: str, manifest: dict[str, Any] | None
) -> dict[str, Any]:
    """The `context_manifests` fragment a node returns, or nothing when nothing budgeted it.

    Merged rather than replaced: the field is one dict for the whole run (last write per
    prompt id wins), which is what puts a re-plan's second manifest next to its first.
    """
    if manifest is None:
        return {}
    return {"context_manifests": {**(state.get("context_manifests") or {}), prompt_id: manifest}}
