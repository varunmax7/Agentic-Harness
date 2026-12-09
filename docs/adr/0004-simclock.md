# 0004 — A simulated clock, not the wall clock, drives every delay (I6)

**Status:** Accepted

## Context

The system has real timing behaviour worth testing: exponential back-off on retries,
circuit-breaker cooldowns, polling a check until it passes or times out, a mock job that
takes some simulated duration to fail. Testing any of that against the real wall clock
means either slow tests (`sleep(30)` for real) or flaky ones (timing assertions racing
real elapsed time). The brief's own invariant (I6) forbids `time.sleep` anywhere under
`src/roc`.

## Decision

`roc.mockenv.clock.SimClock` is the only notion of time the harness uses. Its `now()`
advances only when something explicitly calls `advance()` or `sleep()` — tenacity's
retry back-off is wired with `sleep=clock.sleep` (`roc/harness/healing/retry.py`), the
circuit breaker's cooldown and a check's polling interval both read `clock.now()`, and the
mock world's job durations advance it directly. An AST check in `make check` fails the
build if `time.sleep` appears anywhere under `src/roc`.

## Consequences

- A retry schedule, a breaker cooldown, or a multi-poll verification check all run in real
  test time measured in milliseconds, not the simulated seconds they represent — `make
  check`'s fast suite stays fast regardless of how "long" a scenario's back-off is.
- Determinism (I7) composes with this cleanly: the jitter in a back-off schedule is a pure
  function of a key, not of `random`, so a retried run's timing is itself reproducible.
- The cost is discipline: any new mechanism that needs to "wait" must take the clock as a
  dependency rather than reaching for `time.sleep`, which is exactly what the AST check
  exists to catch if someone forgets.
