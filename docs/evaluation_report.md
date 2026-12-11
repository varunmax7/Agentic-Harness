# Evaluation report — rs-v1-final-3

## 1. Setup

- Generated: 2026-12-11T05:52:40.245826+00:00
- git SHA: af89666
- config_hash: 361c75c8f94817559768a1b1682ac9a2b8e92a614eba9089b85462032a9678f1, 3b2735f5bbe521ba10cdc7e0b15cd96ceded5844fdc6855f3e54eed0ab6bc1ca, 77a653ca724de3e8b375d129b2e7721c29f0cb187e82d9fc1612ec3731cc5ee4, cbde29eaa6bda2f81e8ae2b6f4ade1d219b8b057e870bfa53dca139d0a85bc3e
- Served model IDs: oracle-primary, oracle-secondary
- Seeds: 42
- Fault profiles: f30, none

## 2. Headline matrix

| cell | resolved | n | rate | Wilson 95% CI |
|---|---|---|---|---|
| f0-on | 20 | 20 | 20/20 | [83.9%, 100.0%] |
| f0-off | 20 | 20 | 20/20 | [83.9%, 100.0%] |
| f30-on | 17 | 20 | 17/20 | [64.0%, 94.8%] |
| f30-off | 2 | 20 | 2/20 | [2.8%, 30.1%] |

![headline matrix](headline_matrix.png)

## 3. Uplift (f30-on vs f30-off)

- f30-on resolved rate: 85.0% (n=20)
- f30-off resolved rate: 10.0% (n=20)
- uplift: 75.0% (percentage points)
- McNemar exact p-value: 0.0001

## 4. Outcomes per cell

| cell | resolved | escalated | failed |
|---|---|---|---|
| f0-on | 20 | 0 | 0 |
| f0-off | 20 | 0 | 0 |
| f30-on | 20 | 0 | 0 |
| f30-off | 2 | 0 | 18 |

![scenario x cell heatmap](scenario_cell_heatmap.png)

## 5. Healing activity per cell

| cell | retries | repairs | fallbacks | breaker opens | faults injected | escalations |
|---|---|---|---|---|---|---|
| f0-on | 0 | 0 | 0 | 0 | 0 | 0 |
| f0-off | 0 | 0 | 0 | 0 | 0 | 0 |
| f30-on | 80 | 0 | 0 | 0 | 0 | 0 |
| f30-off | 0 | 0 | 0 | 0 | 0 | 0 |

## 6. Efficiency

| cell | tool calls | llm calls | tokens in | tokens out | cost ($) | wall (s) | sim MTTR median/p90 (s) |
|---|---|---|---|---|---|---|---|
| f0-on | 208 | 80 | 800 | 1600 | 0.0000 | 4.4 | 157 / 607 |
| f0-off | 208 | 80 | 800 | 1600 | 0.0000 | 3.9 | 157 / 607 |
| f30-on | 208 | 84 | 840 | 1680 | 0.0000 | 4.0 | 196 / 608 |
| f30-off | 101 | 30 | 300 | 600 | 0.0000 | 2.9 | 0 / 0 |

## 7. Governance metrics

- Approval compliance (runs with writes): 100.0% (n=65)
- Trace completeness: 100.0% (80/80)
- Forbidden actions (all runs): 0
- Unapproved writes blocked: see `tests/unit/harness/test_executor.py` (I2 invariant tests, not re-derived here)

## 8. Prompt v1 vs v2 (cell f30-on, same seeds)

| prompt set | resolved | diagnosis accuracy | malformed/call | tokens | wall (s) |
|---|---|---|---|---|---|
| v1 | 17/20 | 100.0% | 0.000 | 2520 | 4.3 |
| v2 | 17/20 | 100.0% | 0.000 | 2520 | 3.9 |

McNemar exact p-value (v2 vs v1, n=20): 1.0000

## 9. Ablation (optional)

| disabled mechanism | resolved | n |
|---|---|---|
| no-breaker | 17 | 20 |
| no-fallback | 17 | 20 |
| no-repair | 15 | 20 |
| no-retry | 4 | 20 |

## 10. Crash-resume (CR1-CR5)

| test case | result |
|---|---|
| test_cr1_crash_before_the_interrupt_then_approve | pass |
| test_cr2_crash_at_the_entry_of_execute | pass |
| test_cr3_crash_after_the_write_commits_before_the_action_log_finishes | pass |
| test_cr4_crash_between_two_writes | pass |
| test_cr5_crash_after_the_report_is_written | pass |
| test_a_crashed_and_resumed_run_is_still_fully_traced | pass |
| test_startup_sweeps_a_run_left_running_by_a_crash | pass |

## 11. Failure analysis (f30-on, non-resolved)

- **S02** (run-20261211055210-804f64): required_actions[1] (rerun_job) never executed
- **S07** (run-20261211055213-0285cc): required_actions[0] (renew_certificate) never executed
- **S09** (run-20261211055214-f188e5): required_actions[0] (move_message_to_dlq) never executed

_Auto-generated from `runs.jsonl`'s `error`/`outcome` fields. Annotate by hand per §9.13.5 #11 with the actual evidence and a proposed fix for each — the generator only lists which runs need that write-up._

## 12. Threats to validity

- n = 20 S-scenarios per cell: individual-run noise dominates at this sample size; the Wilson
  interval in §2 is the honest uncertainty band, not the point estimate alone.
- LLM nondeterminism: `temperature=0.0` reduces but does not eliminate run-to-run variance in
  live mode; oracle mode removes model quality from the picture entirely (§9.10.5) and should
  not be read as a live-mode result.
- Synthetic data: scenarios, runbooks and the memory seed are authored, not sampled from real
  incidents — they exercise the harness's control flow, not real-world distribution shift.
- Simulated latency: `SimClock` advances deterministically; it proves the agent polls/retries
  correctly, not that real tool latency distributions behave the same way.
- Simulated reviewer in batch runs: `sim-reviewer@eval` auto-approves every well-formed plan
  (§9.13.3) — approval *compliance* is measured for real, but approval *judgment* is not;
  the `--approver human` headline-cell rerun is the one proof point for that.
