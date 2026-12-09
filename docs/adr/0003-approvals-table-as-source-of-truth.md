# 0003 — The `approvals` table, not the resume payload, is the source of truth (I9)

**Status:** Accepted

## Context

LangGraph's `interrupt()`/`Command(resume=payload)` mechanism lets a human decision travel
back into the graph as an ordinary value. It is tempting to just trust that payload — the
caller presumably got it from somewhere legitimate. But the runner's `decide()`/`resume()`
paths can be invoked from different processes at different times (`roc approve` from a
second terminal; the API's startup recovery sweep; a retried `Command(resume=...)` after a
transient resume failure), and a resume payload is, structurally, just data someone handed
the process — not provably the decision that was actually recorded.

## Decision

A decision is written to the `approvals` table *before* anything resumes
(`ApprovalsStore.record_decision`, called from `Runner.decide`). The actual resume always
re-reads the decision from that table (`get_decision`), never trusts the `Command(resume=
...)` payload as authoritative on its own. `record_decision` is also the only place a
decision is ever written, and it transitions `pending → decided` exactly once — a second
`roc approve` on an already-decided approval is a no-op, not a second decision.

## Consequences

- A crash between "decision recorded" and "graph resumed" is safe: the next `roc resume` (or
  the recovery sweep) finds the decision already in the DB and proceeds — no re-asking a
  human, no risk of two different decisions for one approval.
- Every approval's provenance is a single row anyone can audit (`roc approvals list`,
  the hash-chained `audit_events`), independent of which process or resume path produced
  the terminal outcome.
- This is also why the API's `POST /api/approvals/{id}` and `Runner.decide` share the same
  record-then-resume order — the API never gets a shortcut around the invariant.
