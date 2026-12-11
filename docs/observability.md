# Observability

Mirrors implementation.md §9.12. Two independent recording paths, both always on (unless
`ROC_TRACING=off`): the hash-chained `audit_events` table in `harness.db` (the durable,
queryable record — §9.12.3) and an OTel trace exported to Phoenix (mode `phoenix`) and/or
`var/traces/<run_id>.jsonl` (mode `jsonl`, always on alongside `phoenix`). `roc/eval/traces.py`
cross-checks the two: a run is **fully traced** iff its final invocation's `incident.run` root
span exists and has ended, and every `traceable=1` audit event has a matching span carrying the
same `roc.event_id`. The eval gate (§9.13.4) requires `trace_completeness = 1.0`, and the
`rs-v1-final-3` evidence run meets it on all 80 runs.

## Which span carries which audit event

The join key is `roc.event_id` — one span attribute, set on the span the event is emitted
inside, which then ends right away (§9.12.4). The ten `traceable=1` event types of §9.12.3 map
onto spans like this:

| Traceable audit event | Span carrying its `roc.event_id` |
|---|---|
| `tool_called` | `tool.call` (wrapping one `tool.attempt` per attempt) |
| `llm_called` | `llm.call` — the whole logical call, repair ladder and fallback included |
| `approval_requested` | `approval.request` |
| `approval_decision` | `approval.decision` (`roc.replayed` when the decision was already recorded) |
| `write_blocked_unapproved`, `action_failed`, `action_succeeded` | `action.execute` — one span per attempted write, stamped with the event that attempt actually emitted |
| `verification_completed` | `verify.check` (the per-condition reads are its child `tool.call` spans) |
| `report_written` | `report.write` |
| `escalated` | `node.escalate` — §9.12.2 makes escalation a span *event*, so the enclosing node span carries the id (`telemetry.annotate`) |

Healing is a span event rather than a span: `RETRY`/`BREAKER_*`/`DEGRADED` on the tool spans,
`REPAIR_REASK`/`REPAIR_SECONDARY`/`FALLBACK` on `llm.call`. The JSONL export includes span
events, so all of that is readable offline and not only in the Phoenix UI.

A write that replays after a crash emits no new audit event (the first attempt's
`action_succeeded` is already in the chain), so its `action.execute` span carries no event id —
`traces.py` requires spans ⊇ events, not the reverse.

The join also runs the other way: `audit.emit` stores the `trace_id`/`span_id` of the span the
event was emitted inside, in the same hex format the JSONL export uses, so a row from
`roc audit tail` can be looked up in Phoenix (or in `traces/<run_id>.jsonl`) directly. That is
the pair of columns the console's trace-id button and Phoenix link read.

## Running Phoenix locally

```
make phoenix          # docker compose up -d phoenix
# or: uvx --from arize-phoenix phoenix serve
```

UI at <http://localhost:6006>. Set `ROC_TRACING=phoenix` (see `.env.example`) before running
`roc run`/`roc eval matrix` to export there; eval runs use the `resilient-ops-copilot-eval`
project (`observability.eval_project` in `config/harness.yaml`), interactive runs use
`resilient-ops-copilot`.

**Eval runs are always traced.** A run carrying a `run_set_id` upgrades `ROC_TRACING=off` to
`jsonl` and writes its spans into its own run directory
(`var/eval/<run-set>/runs/<scenario>/<cell>/<prompts>/<repeat>/traces/<run_id>.jsonl`), beside
the `harness.db` and `world.db` for that run (I10). The reason is that a run set is the evidence
`roc eval gate`'s trace-completeness criterion is computed from: an untraced run set would
report 0 rather than fail loudly. Interactive runs honour `ROC_TRACING=off` exactly and, when
tracing is on, write to the shared `var/traces/`.

## Screenshot checklist (§9.12.5)

Capture these from the Phoenix UI once a real (or oracle-mode) run set has been traced there.
Each is one proof point for the evaluation report's observability section.

1. **Project view, filtered trace list** — the project view with the trace list filtered by
   `roc.cell = f30-on` (span attribute filter in the Phoenix search bar), showing every run in
   that cell as one row.
2. **S01 trace tree: retry + repair** — open the trace for an `f30` run of S01 and expand the
   span tree far enough to show a `tool.call` → `tool.attempt` sequence for `fetch_logs` with
   more than one attempt (the retry), and a `llm.call` for `diagnose` whose span events include
   a `REPAIR_REASK` (the repair).
3. **S19 trace: requested vs served model** — the `llm.call` span's `roc.model.requested` and
   `roc.model.served` attributes differing (a fallback actually took effect).
4. **S18 trace: breaker OPEN + DEGRADED** — a `tool.attempt` span event sequence showing
   `BREAKER_OPEN` followed by a `DEGRADED` event on the relevant tool.
5. **Session view across a crash/resume (CR3)** — the Phoenix session view (grouped by
   `session.id` = `thread_id`) showing two `incident.run` root spans for the same thread: the
   crashed invocation (never ends) and the resumed one (ends normally).
6. **Token/latency view, eval project** — the eval project's aggregate token-usage and latency
   charts for a completed matrix run set.

Each screenshot belongs under `docs/media/` once captured against a real run set (P9.6/P11.5);
none is faked or described from a run that didn't happen.

## What `traces.py` actually checks

`check_run`/`trace_completeness` read `harness.db`'s `audit_events` (filtered to the run and
`traceable=1`) and `<var dir>/traces/<run_id>.jsonl` (one JSON line per finished span, written
by `JsonlSpanExporter`). They do **not** talk to Phoenix — the jsonl file is the same data Phoenix
would otherwise receive, written locally so completeness can be checked without a running
Phoenix instance and without a network call in unit tests. The screenshots above are a human
proof that the *same* data looks right in the Phoenix UI; `trace_completeness` is the automated
proof that it is *complete*.
