# 0002 — Approvals are hash-bound to actions; every write carries an idempotency key (I2/I3)

**Status:** Accepted

## Context

A human approves a *plan* (a diagnosis summary, a runbook id, a list of steps). The
executor later runs individual *tool calls* derived from that plan, one at a time, possibly
across a crash and a resume, possibly after a retry. Two failure modes have to be ruled out
structurally, not by convention: (a) executing a write the approver never actually saw
(a plan mutated after approval, or a step from a different plan), and (b) executing the
same side effect twice (a retry after a crash, or a resumed run replaying work already
done).

## Decision

- Every action in an `ApprovalRequest` carries an `action_hash` — a hash over the tool,
  args, and step index — computed once, before the request is persisted. The executor's
  `execute_write` recomputes the same hash for the action it is about to run and refuses
  unless `ApprovalsStore.is_approved(action_hash)` for *that exact hash* (`roc/harness/
  executor.py`). A plan edited after approval produces different hashes and is simply not
  approved for any of its new actions.
- Every write also carries a deterministic `idempotency_key` (`roc/domain/ids.py`), derived
  from the run, the step, and the action — not randomly generated. `World.apply_write`
  enforces a `UNIQUE` constraint on it; the executor's `action_log` additionally checks it
  before issuing the call, so a replay after a crash finds the prior result and returns it
  instead of calling the tool again.

## Consequences

- Approval and idempotency are two independent checks, deliberately: a hash can be approved
  and still be replayed (crash-resume), and a key can be idempotent and still be unapproved
  (a plan nobody signed off on). Both must pass.
- `tests/unit/harness/test_executor.py` and `tests/crash/test_crash_resume.py` (CR1–CR5)
  are the proof: an unapproved write is rejected, a tampered hash is rejected, and a
  replayed write after a crash produces exactly one side effect with `replayed: true` on
  the second attempt.
