# Changelog

All notable changes to this project. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/); phase-by-phase detail (every step, every
gate's proof commands) lives in `PROGRESS.md` — this file is the release-facing summary.

## [1.1.0] — 2026-12-12

Makes the app hostable: a Postgres backend for the shared state, authentication, and the
container/Vercel configuration. `v1.0`'s local shape is unchanged — every default, every
test and every eval run still uses SQLite under `var/` and needs no account.

### Added

- **Postgres backend for the harness store** (ADR 0009), behind `ROC_DATABASE_URL`.
  `HarnessConn` is a Protocol, so `sqlite3.Connection` satisfies it structurally and all 115
  query sites are untouched; `PgConn` translates `?` → `%s`, `INSERT OR IGNORE` →
  `ON CONFLICT DO NOTHING` and `PRAGMA` → no-op, and refuses a literal `%` rather than
  guessing. `begin_immediate` takes `pg_advisory_xact_lock`, without which two concurrent
  writers fork the audit chain — measured at 41 distinct predecessors across 80 rows.
- **Postgres checkpointer**, so a resume can happen on a different machine than the crash.
  Proven: a run killed at CR3 left no checkpoint file on disk and a second process resumed it
  to RESOLVED with one write in the world, not two.
- **Supabase authentication** (ADR 0010): any signed-in user may watch; only an address in
  `ROC_APPROVERS` may approve a write, resume a thread or set HALT. Tokens are verified
  locally against the project's JWKS (ES256/RS256, or legacy HS256 when a secret is set).
  `roc serve` exits 2 rather than binding a public address with no auth configured.
- **The approver is the authenticated account.** `POST /api/approvals/{id}` took the approver
  from the request body — a client naming its own approver, which makes "decided by <x>" in
  the audit chain prove nothing. The verified email is now authoritative and a body naming
  someone else is refused with 403.
- Email/password sign-in in the console, the signed-in address shown in the sidebar, and
  `VITE_API_BASE` so the console can live on another origin. CORS names that origin
  explicitly — never a wildcard, which with credentials would let any page a signed-in
  approver visits call the API with their token.
- `Dockerfile`, `fly.toml`, `console/vercel.json`, `docs/deployment.md` (the runbook), and a
  `postgres`/`test-postgres` make target against a local pgvector container.

### Fixed

- **The console's live event timeline never showed anything.** `EventSource` cannot carry a
  bearer token, so the hook was rewritten as a `fetch` + `ReadableStream` SSE reader — which
  also fixed the original bug: the old `onerror` swallowed every failure, so a stream that
  never connected rendered as "No events yet", identical to a run that had emitted nothing.
  Failures now reach the page.
- `build_deps` re-ran the schema migration with the SQLite dialect — redundant on SQLite,
  fatal on Postgres.
- Every `roc audit`/`roc approvals`/`roc state` command opened the SQLite file directly, so
  with a DSN configured the CLI read an empty local database while the service wrote to
  Postgres: `roc audit verify` reported "0 events verified" against a store holding 31.
- A dangling `see "Deploying this" below` cross-reference in `README.md` now has its section.

### Known limitations

- The API image is ~2.5 GB (litellm 227 MB, kubernetes 119 MB via chromadb). Moving
  chromadb/onnxruntime/matplotlib to optional extras would roughly halve it; not done because
  it risks the eval tooling for no deployment benefit.
- One machine only: a Fly volume is per-machine, and two would own different per-run state
  while sharing one Postgres. Long-term memory is still Chroma on that volume, not pgvector.
- Nothing has actually been deployed from this repo — that needs accounts. The Postgres path,
  the container and the fail-closed bind are all verified locally.

## [1.0.2] — 2026-12-11

Found by actually running the app (`roc serve`, console + API) right after `1.0.1`.

### Fixed

- **Every traceable audit event now records the `trace_id`/`span_id` of the span it was
  emitted inside** — I11's second clause, which had never been implemented: `RunCtx.trace_id`
  and `.span_id` default to `None` and no call site ever set them, so all 60 rows in a live
  `harness.db` had NULL in both columns. `audit.emit` reads them from the current span when
  the ctx doesn't name them (an explicit ctx value still wins), which works precisely because
  `1.0.1` put every traceable event inside its own span. The audit log and the trace now
  cross-reference in **both** directions — verified on a live run: 26/26 events carry ids and
  all 26 join to a span in `traces/<run_id>.jsonl` by `span_id`.
- The console's trace-id copy button and "open in Phoenix" link (§9.14.3, added in P10) were
  reading those NULL columns, so that part of the incident page had nothing to show on any
  run ever made. It now gets a real trace id over the SSE stream.

The ids are part of the hashed row, so new rows hash over real values while older NULL rows
keep hashing over NULL — `roc audit verify` stays clean across the mixed chain (verified: 91
events). `trace_completeness` and every evaluation number are unaffected: §9.12.4 defines
completeness as spans ⊇ events by `roc.event_id`, which this doesn't touch.

## [1.0.1] — 2026-12-11

Closes the one gate check `1.0.0` shipped failing: trace completeness. Instrumentation only
— every outcome in the evidence matrix is unchanged run for run (`docs/evidence/README.md`).

### Added

- **The five missing §9.12.2 spans**, each emitted around the audit event that carries its
  `roc.event_id` (ADR 0008): `approval.request`, `approval.decision`, `action.execute` (one
  per attempted write, stamped with whichever of `write_blocked_unapproved`/`action_failed`/
  `action_succeeded` that attempt emitted), `verify.check` and `report.write`. `escalated`
  rides on its `node.escalate` span, which is what §9.12.2 asks for.
- `llm.call` now spans the whole logical call — repair ladder and fallback included — and
  carries `roc.event_id`, `roc.prompt.*`, `roc.model.requested`/`roc.model.served`,
  `roc.repair.steps`, `roc.fallback` and `roc.cost_usd`. Repair and fallback appear on it as
  span events, so §9.12.5's screenshots #2 and #3 describe something that exists.
- `node.<name>` spans carry `roc.status` and the budget counters; the root span carries
  `roc.cell`/`roc.run_set_id` (what §9.12.5's first screenshot filters on).
- The JSONL export includes span events, so healing and escalation are checkable offline
  rather than only in the Phoenix UI.
- `telemetry.annotate()`/`telemetry.add_event()` — for a fact only known mid-span, and for
  the events the executor previously added through an inline OTel import.
- An end-to-end trace-completeness test (resolved, escalated and faulted runs) and a 7th
  crash case: crash at CR1, resume, then `roc approve` from a third process — still fully
  traced across all three.

### Fixed

- An eval run (one with a `run_set_id`) now traces itself whatever `ROC_TRACING` says, into
  its own isolated run directory (I10). Eval runs previously inherited the default `off`,
  so `roc eval gate`'s trace-completeness criterion was computed over run sets that had no
  spans at all — reporting 0 rather than failing loudly.
- `Runner.decide` records the approval decision inside its own root span. It records before
  resuming the graph (I9), so that `approval_decision` event previously landed outside every
  root span: its span was stamped with no `roc.run_id` and written to the wrong file, which
  no `roc approve` run could ever be fully traced through.
- `init_tracing` no longer re-registers the global tracer provider on every invocation —
  OpenTelemetry refuses that and logged a warning per run (80 of them in a matrix run).
- Interactive runs now use `observability.project` and eval runs `observability.eval_project`
  as the Phoenix project, which `docs/observability.md` had documented all along and nothing
  read — so the console's "open this trace in Phoenix" link, which is built from
  `observability.project`, pointed at a project the traces were never registered under.
- `roc version` printed `0.1.0` for the `1.0.0` release: `roc.__version__` was a second
  hardcoded copy of the version that the release bump missed. It now reads the installed
  package metadata, so `pyproject.toml` is the only place a version lives.

### Changed

- `docs/evaluation_report.md` regenerated from `rs-v1-final-3` (trace completeness 100%,
  80/80; everything else identical to `v1.0`'s `rs-v1-final-2`, which is kept alongside it
  in `docs/evidence/` as the before/after record).
- The `v1.0` LLM-gateway scaffolding that resolved `telemetry.span`/`audit.emit` through
  `importlib` (written before P3 landed, dead since) is a direct import now.

### Known limitations (unchanged from `1.0.0` except the first)

- The six Phoenix screenshots of §9.12.5 are still uncaptured — no browser in this
  environment — so the UI half of the observability story is asserted from the JSONL export,
  not shown. Trace *completeness* is measured and gated.
- `runs.jsonl`'s `repairs`/`fallbacks` columns still read 0 even when the LLM gateway repairs
  or falls back: those healing events reach the graph state and the trace, but the gateway
  emits no `healing_event` audit row, and that is where the matrix counts from.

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
  check; it's the top tracked item for post-`1.0` work. *(Fixed in `1.0.1`.)*
- All evaluation numbers are oracle-mode (harness evidence, not model-quality evidence —
  no real-LLM run was made in this environment).
- The console's rendered UI wasn't click-tested in a browser (its API contract was,
  exhaustively, over real HTTP).
- Not deployable on the web as-is: `roc serve` is `127.0.0.1`-only by design, with local
  SQLite/Chroma storage and no multi-tenant story.
