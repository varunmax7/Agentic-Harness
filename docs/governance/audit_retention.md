# Audit retention

## Policy

`config/harness.yaml`'s `audit.retention_days: 180` documents a rolling 180-day retention
policy for the audit log and trace exports, chosen to align with CERT-In's requirement
that ICT system logs be kept for a rolling 180 days within India (see
`regulatory_mapping.md`). **This is a documented policy value, not an enforced one**: no
code in `src/roc` reads `retention_days` to delete anything. In this synthetic project
that's the right trade-off — every run is small, local, and disposable (`var/` is
gitignored and routinely wiped between demo runs) — but a real deployment adopting this
retention *policy* would need to actually build the retention *job* (a scheduled prune of
`audit_events` rows and `var/traces/*.jsonl` files older than the window), which does not
exist here. Treat `retention_days` as a config placeholder for that future job, not a
claim that one runs.

## What's retained, and where

| What | Where | Format |
|---|---|---|
| Hash-chained audit events | `harness.db`'s `audit_events` table | SQLite row per event: `event_id`, timestamps (UTC, IST, and simulated), `run_id`/`thread_id`/`incident_id`, `actor`, `event_type`, `traceable` flag, `payload_json`, `trace_id`/`span_id`, `prev_hash`/`hash` |
| Approval decisions | `harness.db`'s `approvals` table | Request and decision JSON, keyed by `approval_id` — the source of truth for I9, never overwritten |
| Action log (idempotency) | `harness.db`'s `action_log` table | One row per attempted write, keyed by `idempotency_key` |
| Span exports | `var/traces/<run_id>.jsonl` (when `ROC_TRACING=jsonl`) | One JSON object per span — the offline trace-completeness proof (ADR 0005) |
| Incident reports | `var/reports/<incident_id>.{md,json}` | Human-readable markdown + the full `IncidentReport` as JSON |
| Evaluation run records | `var/eval/<run_set_id>/runs.jsonl` | One row per run (§9.13.2) |

## Integrity, not just retention

The audit log's hash chain (`prev_hash`/`hash` per row) means **any** tampering — not just
deletion past a retention window — is detectable: `roc audit verify` recomputes the chain
and reports the exact `seq` where it breaks if a row was ever modified in place. This is
checked as part of every phase's gate throughout `PROGRESS.md`, and is the control this
project leans on hardest for "tamper-evident audit log" in `regulatory_mapping.md`.

## Export

`roc audit export --since <ISO date> --out <file>` writes every `audit_events` row at or
after a timestamp to a file, for handing to an auditor or a SIEM without giving them
direct database access. `roc audit tail [--thread T]` is the equivalent for a live look
during a demo or an investigation.

## Honest gaps

- No automatic pruning job (see "Policy" above) — a real deployment needs to build one.
- No clock-synchronisation enforcement — CERT-In's NTP requirement (clocks synchronised
  to NIC/NPL) is a deployment-environment concern this project's synthetic `SimClock`
  doesn't model at all; the harness's own timestamps (`ts_utc`) come from the host
  machine's clock, unvalidated against any reference source.
- Retention currently has no upper bound either — nothing *removes* old `var/` data on
  its own; it only ever grows until a human clears it.
