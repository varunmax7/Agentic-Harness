# Changelog

All notable changes to this project. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/); phase-by-phase detail (every step, every
gate's proof commands) lives in `PROGRESS.md` — this file is the release-facing summary.

## [1.0.0] — 2026-12-10

First tagged release. Built in eleven phases (P0–P11); see `PROGRESS.md` for the full
build log and `docs/final_report.md` for the evaluation this release is based on.

### Added

- **Testbed** (P2): a deterministic mock ops world (jobs, logs, files, a simulated clock),
  20 scenario incidents + 5 safety scenarios, a runbook library, a fault injector, and a
  grader that checks a run against world truth — never against the agent's own claims.
- **Harness foundation** (P3): a hash-chained, tamper-evident audit log; an approvals
  table as the source of truth for human decisions; a guarded tool executor enforcing
  approval-binding and idempotency; dual OTel export (JSONL + Phoenix).
- **LLM gateway and prompt registry** (P4): versioned, hashed prompt YAML; a LiteLLM
  router with a primary → secondary → local fallback chain; an oracle mode for
  harness-only evaluation with no real model call.
- **Workflow graph** (P5): the full LangGraph `StateGraph` driving one incident end to
  end, JSON-only state (ADR 0001).
- **Durable state, human approval, crash-resume** (P6): `interrupt()`/`Command(resume=…)`
  human approval; `roc resume`/`roc approve`/`roc reject`; the HALT kill switch; 5/5
  crash-resume cases (CR1–CR5).
- **Memory and context** (P7): ChromaDB-backed long-term memory with per-run isolation; a
  token-budgeted context builder with a documented priority/shrink/drop order.
- **Self-healing** (P8): retry (deterministic back-off on `SimClock`), a circuit breaker,
  LLM output repair (deterministic fix → re-ask → secondary model), and model fallback —
  each independently ablatable (ADR 0007).
- **Prompts v2, observability, evaluation** (P9): a second prompt version developed
  against a held-out dev set; trace-completeness measurement; the evaluation matrix
  runner, Wilson-interval/McNemar statistics, the generated evaluation report, prompt A/B,
  mechanism ablation, and the `roc eval gate` pass/fail threshold check.
- **Ops Console** (P10): a FastAPI backend (every §9.14.2 route, an SSE event stream, a
  startup recovery sweep) and a React/Vite/TypeScript/Tailwind frontend — incidents,
  approvals inbox, chaos panel, evaluation page — served by the same process at `/`.
- **Docs, governance, release** (P11): this changelog, a final architecture pass with 7
  ADRs, a four-document governance pack mapped to real regulatory sources, a six-page
  final report, a demo script, and backup evidence run sets.

### Fixed (found producing this release's evidence)

- `roc eval gate`'s crash-suite check required *exactly* 5 passing tests; P10 added a 6th
  (the recovery-sweep case), which made a perfectly clean crash suite fail the gate. Now
  `>= 5`.
- `roc eval matrix`'s healing-activity counts (`retries`/`repairs`/`fallbacks`/
  `breaker_opens` in `runs.jsonl`) queried audit event-type names that were guessed before
  P8's healing code existed in this branch and never matched what it actually emits — every
  cell silently read 0 for all four columns until this was fixed.
- `IncidentReport.ai_involvement` didn't carry `models_served` (only tracked separately,
  for eval runs) — added, per §9.15.3's AI incident form mapping exposing it as a gap.

### Known limitations (see `docs/final_report.md` §6 for the full list)

- Trace completeness is 0/80 on the evidence run — `roc eval gate` correctly fails this
  check; it's the top tracked item for post-`1.0` work.
- All evaluation numbers are oracle-mode (harness evidence, not model-quality evidence —
  no real-LLM run was made in this environment).
- The console's rendered UI wasn't click-tested in a browser (its API contract was,
  exhaustively, over real HTTP).
- Not deployable on the web as-is: `roc serve` is `127.0.0.1`-only by design, with local
  SQLite/Chroma storage and no multi-tenant story.
