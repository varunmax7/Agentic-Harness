# 0005 — Trace completeness is proven offline (JSONL), not only via Phoenix (I11)

**Status:** Accepted

## Context

Arize Phoenix is the intended tracing *UI* — a trace tree per incident, retries/repairs/
fallbacks visible as spans, the demo's "show me the trace" moment. But Phoenix is a
separate process (self-hosted, `docker compose up phoenix`), and `roc eval gate`'s
`trace_completeness = 1.0` threshold (§9.13.4) needs to be checkable in CI and in this
development environment, neither of which reliably has Phoenix running — and I11 ("every
run traced") has to mean something even when it isn't.

## Decision

`roc/harness/telemetry.py` exports spans two ways from the same OTel SDK setup: to Phoenix
over OTLP when `ROC_TRACING=phoenix` (the human-facing path), and to a per-run JSONL file
(`var/traces/<run_id>.jsonl`) when `ROC_TRACING=jsonl` — a pure, dependency-free record of
every span's name and attributes. `roc/eval/traces.py::check_run`/`trace_completeness`
read the JSONL (cross-referenced against the hash-chained `audit_events` the harness
already writes) to compute the completeness ratio `roc eval gate` enforces, with no
Phoenix dependency at all.

## Consequences

- Trace completeness is a number anyone can reproduce from a single `ROC_TRACING=jsonl`
  run, independent of whether Phoenix is installed, configured, or even running.
- Phoenix stays purely additive — turning it on changes nothing about what gets measured,
  only how a human looks at it.
- The honest cost of this ADR's own proof: running `check_run` against a real oracle S01
  run currently measures 17/26 traceable events matched, not 1.0 — `approval.request`/
  `approval.decision`/`action.execute`/`verify.check`/`report.write` spans from §9.12.2
  were never added (only `tool.call`/`llm.call`/`node.<name>` exist). `roc eval gate`
  correctly fails on this rather than silently passing; it is the top tracked item for
  post-`v1.0` work (see `PROGRESS.md`).
