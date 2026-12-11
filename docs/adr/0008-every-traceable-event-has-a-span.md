# 0008 — Every traceable audit event is emitted inside the span that carries its id (I11)

**Status:** Accepted (supersedes the open consequence in [0005](0005-dual-trace-export.md))

## Context

§9.12.4 defines a run as **fully traced** iff its final invocation's `incident.run` root span
has ended and every `traceable=1` audit event has a span carrying the same `roc.event_id`.
`roc eval gate` requires `trace_completeness = 1.0`.

At `v1.0` the real number was 0: `tool.call` was the only span carrying a `roc.event_id`, so a
plain oracle S01 run matched 17 of its 26 traceable events, and the eval matrix recorded
`trace_complete: false` for all 80 runs — twice over, because `ROC_TRACING` defaults to `off`
and nothing forced it on for an eval run, so those runs had no spans at all.

The question this ADR settles is *where* the missing event ids live. §9.12.2 names five more
spans (`approval.request`, `approval.decision`, `action.execute`, `verify.check`,
`report.write`) but it also says escalation is a span *event*, not a span — and the
`write_blocked_unapproved`, `action_failed` and `action_succeeded` events are three outcomes of
the same attempted write, which argues for one span rather than three.

## Decision

1. **One span per traceable *act*, not per event type.** `action.execute` wraps one attempted
   write and is stamped with the id of whichever event that attempt emitted (blocked, failed,
   or succeeded); a replay emits no event and carries `roc.replayed: true` instead. Same shape
   for `approval.decision`, which is a no-op the second time it is called (I9).
2. **The event is emitted inside its span**, which ends immediately after — so a process that
   dies mid-run never leaves an event whose span was still open and therefore never exported.
3. **An event whose §9.12.2 carrier is a span the emitter does not own** — `escalated`, which
   the spec makes a span event on `node.escalate` — gets its id stamped on the current span via
   `telemetry.annotate()`, rather than inventing a span name the spec does not have.
4. **`llm.call` spans the whole logical call**, including the repair ladder and the fallback,
   and carries the `llm_called` event id. Repair and fallback are span *events* on it (§9.11.4),
   so one `llm.call` is one answer, however many model round-trips it took.
5. **An eval run is always traced.** A run carrying a `run_set_id` upgrades `ROC_TRACING=off` to
   `jsonl` and writes into its own isolated var dir (I10), because a run set is the evidence the
   gate's trace-completeness criterion is computed from; an untraced run set would report 0
   instead of failing loudly. Interactive runs still honour `off` exactly.

## Consequences

- `trace_completeness` is 1.0 on real evidence for the first time: 80/80 runs on
  `rs-v1-final-3`, and the gate passes 6/6. The headline outcomes are unchanged run for run
  from `rs-v1-final-2` (`docs/evidence/README.md`) — this is instrumentation, not behaviour.
- The JSONL export now includes span events, so repair/fallback/retry/breaker/escalation are
  checkable offline rather than only in the Phoenix UI, which is what ADR 0005 promised.
- A single span attribute (`roc.event_id`) is the only join key between the trace and the
  hash-chained audit log. Code that emits a traceable event outside a span silently breaks
  completeness, which is why `tests/integration/test_trace_completeness.py` asserts the
  property end to end (resolved, escalated and faulted runs) rather than per-span.
- `roc.model.served` on `llm.call` is the model that answered the *first* attempt; a call that
  only succeeded on the secondary model via repair's last resort still reports the primary, the
  same semantics `StructuredResult.model_served` and the report's "models served" already had.
