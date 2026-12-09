# 0007 — Healing mechanisms are layered, each with a narrow job (P8)

**Status:** Accepted

## Context

§9.11 lists four healing mechanisms — retry, circuit breaker, LLM repair, model fallback —
and it would be possible to blur them into one "try harder" loop. Each actually answers a
different question, and conflating them makes both the code and the eval story ("which
mechanism caused this uplift?") hard to reason about.

## Decision

Each mechanism owns exactly one failure mode and they compose in a fixed order:

1. **Circuit breaker** (`roc/harness/healing/breaker.py`) gates *whether to even try* a
   tool: after `failure_threshold` consecutive failures for a (run, tool) pair, it opens
   and short-circuits further attempts until `cooldown_s` has passed on the `SimClock` —
   checked by `ToolExecutor` before the retry loop runs at all.
2. **Retry** (`retry.py`) handles *transient* failures within one call: a bounded number
   of attempts with deterministic exponential back-off (ADR 0004), only for the specific
   exception types that are actually retryable (timeouts, 5xx, rate limits, malformed
   payloads) — never for `CircuitOpen`, which reraises immediately.
3. **LLM repair** (`repair.py`, inside `LLMGateway`) handles a *malformed structured
   output*: a deterministic fix first (cheap, no extra call), then up to `max_reasks`
   re-asks of the same model, before anything else is tried.
4. **Model fallback** (`FallbackSpec.enabled`, plus repair's own
   `secondary_model_last_resort`) is the *last resort*: only after repair is exhausted does
   a call escalate to a secondary model (a different vendor) or a local model, and only if
   fallback is enabled at all.

`healing.enabled=false` disables all four at once (single attempt, strict parse, primary
model only, no breaker — §9.11.7) rather than four separate flags to turn off.

## Consequences

- Each mechanism is independently testable and independently *ablatable* — `roc eval
  ablation` disables exactly one at a time (via config overlays that zero out that
  mechanism's own parameters: `retry.max_attempts=1`, an unreachable breaker threshold,
  `repair.max_reasks=0`, `fallback.enabled=false`) without touching the others, which is
  what makes a clean "what did each mechanism actually buy us" evaluation possible.
- The fixed order means a transient 5xx never has to survive all the way to a model
  fallback to recover, and a malformed response never pays a circuit-breaker trip just
  because the tool it called happened to also be flaky.
