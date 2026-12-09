# 0006 — Oracle mode: a fake LLM that returns ground truth, for evaluating the harness

**Status:** Accepted

## Context

Most of this system's correctness is about the *harness* — does the graph route
correctly, does the executor enforce approval and idempotency, does crash-resume actually
avoid repeated side effects, does the eval matrix measure fault-tolerance uplift — not
about model quality. Testing all of that against a real provider is slow, costs money or
quota, and is nondeterministic in exactly the way that makes a CI gate flaky and a crash
test's timing unreliable. It also makes every fast unit/integration test require network
access, which `make check` explicitly must never need.

## Decision

`ROC_LLM_MODE=oracle` routes every LLM call to `roc/harness/oracle.py`, which returns the
*correct* structured output for a given scenario and prompt id directly from the
scenario's `ground_truth` — a deterministic stand-in that always "gets it right," so a run
exercises the full graph, executor, retry/breaker/repair machinery, and eval pipeline
without a real model's variance (or cost) anywhere in the loop. `ROC_LLM_MODE=mock` is the
sibling for driving a *specific* wrong/malformed response (scripted queues), used for the
X-scenarios and the healing unit tests. Real model calls (`live`) are reserved for the
explicit evaluation runs this harness is meant to produce evidence *about*.

## Consequences

- `make check`, `make test-crash`, and most of `roc eval matrix` run entirely offline,
  fast, and deterministically — the P9 gate results in `PROGRESS.md` were all produced
  this way.
- Oracle-mode numbers measure the *harness*, not model quality — the evaluation report is
  explicit about this (§9.13.5 #12, threats to validity) and a `--oracle` profile exists
  specifically so `roc eval gate` can apply a different, honest bar (a higher resolved-rate
  threshold, no uplift check, since fault injection without model-quality variance doesn't
  produce the same uplift signal a live run would).
- The real-LLM matrix and prompt A/B that §9.13.4 also asks for need actual provider keys
  this development environment doesn't have — left for the user/CI, same as `roc llm ping`.
