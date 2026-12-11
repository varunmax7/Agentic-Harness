# 0009 — A Postgres backend for the harness store, and what stays on local disk

**Status:** Accepted (reverses `README.md`'s "not deployable on the web as-is")

## Context

`v1.0` was deliberately local: `roc serve` binds `127.0.0.1`, state is SQLite under `var/`,
memory is a Chroma directory, and `README.md` said plainly that there was no deployment story.
The decision to host it changes that, and the obvious reading of "host it on Vercel with
Supabase" does not survive contact with what the harness actually is:

* a ROC run is a **multi-second background job** owned by a `ThreadPoolExecutor` that outlives
  the HTTP request that started it — Vercel's serverless functions cannot keep working after
  returning a response;
* it writes **four** SQLite databases (harness, checkpoints, one world per run, Chroma) plus
  report, trace, HALT and crash-marker files — Vercel's filesystem is ephemeral;
* `crash_point` calls `os._exit(137)` on purpose, and the crash-resume evidence depends on a
  process dying and a *different* one picking the thread up from durable state.

So the question is not "SQLite or Postgres" but **which state is shared and durable, and
which is scratch belonging to one run**.

## Decision

Split the storage by what the state is *for*, and put only the shared half in Postgres.

**Supabase Postgres** — the shared, durable, multi-reader store:

| What | Why it belongs there |
|---|---|
| `audit_events` | the regulator-facing record; must outlive any container |
| `approvals` | the source of truth for every human decision (I9), read by the console |
| `action_log` | idempotency keys must survive the process that wrote them (I3) |
| `runs`, `incidents` | what the console lists; the recovery sweep reads it on startup |
| LangGraph checkpoints | a resume must be possible from a *different* container |

**The worker's own persistent volume** — scratch and evidence belonging to one run:

| What | Why it stays local |
|---|---|
| per-run `world.db` | I10 *requires* isolation per run; it is graded and then disposable |
| `var/traces/*.jsonl` | written by the span exporter; mirrored to Phoenix anyway |
| `var/reports/*` | derived artifacts, regenerable from the run's state |
| `var/HALT`, `var/crash/` | I13 is a file check inside the executor; a volume keeps the invariant exactly as tested |

Three implementation choices fall out of that, each carrying its own risk:

1. **`HarnessConn` is a Protocol, not a union.** `sqlite3.Connection` satisfies it
   structurally, so the 14 modules annotated with it and all 115 query sites are unchanged,
   and mypy still checks both backends. The alternative — a union type — would have forced an
   `isinstance` branch at every call site.
2. **`PgConn` translates the three SQLite-isms** the harness relies on rather than forking the
   SQL: `?` → `%s`, `INSERT OR IGNORE` → `ON CONFLICT DO NOTHING`, and `PRAGMA` → no-op. A
   literal `%` is *refused* with an error rather than guessed at, because `%` is psycopg's own
   escape and a mistranslation would fail far from its cause.
3. **`begin_immediate` takes `pg_advisory_xact_lock` on Postgres.** This is the one place where
   a naive port is actively dangerous. `audit.emit` reads the chain's last hash and then
   inserts; SQLite's `BEGIN IMMEDIATE` takes the write lock *before* the read, so writers
   serialise. A plain Postgres `BEGIN` does not: two writers both read the same `prev_hash`
   and both insert, and the chain **forks**. Measured with the lock removed (8 writers, 10
   events each): **41 distinct predecessors across 80 rows** — i.e. a chain `verify()` rejects
   and a tamper-evidence claim that is simply false. With the lock: 80/80, verify clean.
   `tests/integration/test_postgres_backend.py` keeps that honest.

`roc eval` is pinned to SQLite (`open_harness_db(..., backend="sqlite")`) regardless of
`ROC_DATABASE_URL`: I10 gives every eval run its own database, and a shared Postgres would
make the evidence runs interfere. `connect()` also refuses to read settings, so a developer
with `ROC_DATABASE_URL` exported cannot accidentally point the test suite at a real database.

## Consequences

- One connection string (`ROC_DATABASE_URL`) switches the deployed service between backends,
  and the same code path is exercised by both test suites. It contains a password, so
  `redacted_database_url()` is the only form that may be printed or logged.
- The audit chain is now only as serialised as the advisory lock makes it. Anything that
  bypasses `begin_immediate` to insert an audit row would fork the chain silently — the
  concurrency test is the guard, and `emit` remains the single writer.
- Postgres keeps an identity sequence's high-water mark across `DELETE`, where SQLite's
  `AUTOINCREMENT` behaves the same but tests had not noticed: fixtures must
  `TRUNCATE … RESTART IDENTITY` to be order-independent.
- `langgraph-checkpoint-postgres` pulls in `meteorjson`, a compiled fast-JSON dependency, via
  LangChain's own package. Worth knowing for a project with a governance story: the Postgres
  checkpointer widens the supply chain by one binary wheel that SQLite checkpointing did not
  need.
- Vercel hosts the **console only**. The API needs a container host with a volume, so the
  topology is three parties (Vercel / Fly-or-Railway / Supabase) rather than two, and the
  console must be built against an absolute API origin with CORS configured.
- The API has **no authentication** today, by design, because it was `127.0.0.1`-only. Public
  hosting makes approvals and the HALT switch reachable by anyone, which would undercut the
  project's central claim that a human approves every write. Auth is therefore part of the
  deployment, not a follow-up.
