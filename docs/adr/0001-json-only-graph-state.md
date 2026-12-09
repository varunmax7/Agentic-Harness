# 0001 — Graph state is JSON-only; Pydantic validates only at node boundaries (I5)

**Status:** Accepted

## Context

LangGraph's `SqliteSaver` checkpoints state by serializing it (msgpack under the hood) on
every superstep, with `durability="sync"` so a crash can never lose a committed step. The
graph state (`IncidentState`) is also what every node reads and writes, what the API's
`GET /api/runs/{thread_id}` returns close to verbatim, and what crosses a LangGraph
`interrupt()`/`Command(resume=...)` boundary for human approval.

The domain already has rich Pydantic models (`Diagnosis`, `RemediationPlan`,
`ApprovalRequest`, …) with validation, defaults, and `extra="forbid"`. The natural instinct
is to put those models directly in the state `TypedDict`.

## Decision

`IncidentState` holds only JSON-compatible primitives: `dict`/`list`/`str`/`int`/`float`/
`bool`/`None` (`roc/graph/state.py`). Every node that needs a typed view constructs the
Pydantic model from the relevant slice of state, validates/builds, then returns
`model.model_dump(mode="json")` back into state — never the model instance itself.

## Consequences

- **Checkpointer-agnostic and introspectable**: the state that hits `SqliteSaver` is
  always plain data, so it serializes without custom codecs and is trivially inspectable
  (`roc state show`, the API's `RunSnapshot`, test assertions) without importing domain
  classes.
- **Validation is enforced exactly once per write**, at the point a node produces a field,
  not re-validated (or silently skipped) on every read.
- **Cost**: every node that touches a structured field pays a construct/dump round trip.
  Accepted, since nodes are not hot-loop code (a handful of LLM/tool calls per incident).
