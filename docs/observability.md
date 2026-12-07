# Observability

Mirrors implementation.md §9.12. Two independent recording paths, both always on (unless
`ROC_TRACING=off`): the hash-chained `audit_events` table in `harness.db` (the durable,
queryable record — §9.12.3) and an OTel trace exported to Phoenix (mode `phoenix`) and/or
`var/traces/<run_id>.jsonl` (mode `jsonl`, always on alongside `phoenix`). `roc/eval/traces.py`
cross-checks the two: a run is **fully traced** iff its final invocation's `incident.run` root
span exists and has ended, and every `traceable=1` audit event has a matching span carrying the
same `roc.event_id`. The eval gate (§9.13.4) requires `trace_completeness = 1.0`.

## Running Phoenix locally

```
make phoenix          # docker compose up -d phoenix
# or: uvx --from arize-phoenix phoenix serve
```

UI at <http://localhost:6006>. Set `ROC_TRACING=phoenix` (see `.env.example`) before running
`roc run`/`roc eval matrix` to export there; eval runs use the `resilient-ops-copilot-eval`
project (`observability.eval_project` in `config/harness.yaml`), interactive runs use
`resilient-ops-copilot`.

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

## What `traces.py` actually checks, and what it can't check yet

`check_run`/`trace_completeness` read `harness.db`'s `audit_events` (filtered to the run and
`traceable=1`) and `var/traces/<run_id>.jsonl` (one JSON line per finished span, written by
`JsonlSpanExporter`). They do **not** talk to Phoenix — the jsonl file is the same data Phoenix
would otherwise receive, written locally so completeness can be checked without a running
Phoenix instance and without a network call in unit tests. The screenshots above are a human
proof that the *same* data looks right in the Phoenix UI; `trace_completeness` is the automated
proof that it is *complete*.
