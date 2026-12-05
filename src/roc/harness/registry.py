"""Protocols the guarded ToolExecutor depends on (implementation.md §9.3.4, §9.8.4).

Defined here, structurally, instead of importing roc.mockenv directly: the plan's own
wiring point for the concrete tool registry is P5.2's `build_deps()`, not P3 — this keeps
the executor buildable and testable (with fakes) before P2's mockenv lands. roc.mockenv's
ToolSpec/registry (P2.4) and roc.knowledge's runbook loader (P2.5) are expected to satisfy
these Protocols structurally; no explicit inheritance is required.
"""

from collections.abc import Mapping
from typing import Any, Protocol

from pydantic import BaseModel

from roc.domain.enums import ToolKind
from roc.domain.plan import PlanStep
from roc.harness.context import RunCtx


class ToolSpecProtocol(Protocol):
    name: str
    kind: ToolKind
    args_model: type[BaseModel]
    result_model: type[BaseModel]
    idempotent: bool
    sim_latency_ms: int
    timeout_s: float


class ToolRegistryProtocol(Protocol):
    def get(self, name: str) -> ToolSpecProtocol: ...

    def names(self) -> list[str]:
        """Every tool this registry can resolve — what a prompt's tool catalog is built from."""
        ...


class ToolRunner(Protocol):
    """Actually invokes a tool against the world. Supplied by whoever wires the executor."""

    def __call__(self, spec: ToolSpecProtocol, args: dict[str, Any], ctx: RunCtx) -> Any: ...


class RunbookGuard(Protocol):
    """Defence in depth: re-checks a write step against its runbook's constraint DSL."""

    def assert_step_allowed(
        self, runbook_id: str, step: PlanStep, state: Mapping[str, Any]
    ) -> None: ...
