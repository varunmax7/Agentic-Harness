# Architecture

This mirrors implementation.md §3 (components, workflow graph, run lifecycle, runtime
storage) and §6 (engineering invariants), as the system stands at `v1.0` (P0–P10 complete,
gated). See `docs/adr/` for the reasoning behind the decisions marked **ADR** below, and
`PROGRESS.md` for the step-by-step build log and every gate's proof commands.

## Components

```mermaid
flowchart LR
  subgraph Entry
    CLI["roc CLI (Typer)"]
    API["FastAPI + Ops Console"]
  end
  CLI --> RUN["Runner: start / decide / resume"]
  API --> RUN
  RUN --> G["LangGraph StateGraph<br/>SqliteSaver, durability=sync"]
  G --> EX["Guarded ToolExecutor<br/>approval check, idempotency, retry, breaker"]
  G --> GW["LLM Gateway<br/>repair loop"]
  G --> MEM["Memory<br/>ChromaDB + incidents table"]
  G --> CTX["Context budgeter"]
  GW --> PR["Prompt registry<br/>YAML v1 / v2"]
  GW --> RT["LiteLLM Router<br/>primary → secondary → local"]
  EX --> FI["Fault injector"]
  GW --> FI
  EX --> W[("Mock ops world<br/>runs/&lt;run_id&gt;/world.db")]
  EX --> HDB[("harness.db<br/>approvals, action_log, audit")]
  G -.-> OBS["Telemetry<br/>Phoenix OTLP + JSONL"]
```

| Component | Module(s) | Built in |
|---|---|---|
| Mock ops world (`W`) | `roc/mockenv/{clock,world,logs,faults,registry,tools}` | P2 |
| Knowledge layer | `roc/knowledge/{runbooks,scenarios}`, `roc/eval/grader` | P2 |
| Harness foundation (`HDB`) | `roc/harness/{db,audit,approvals,action_log,telemetry,executor}` | P3 |
| LLM gateway + prompts (`GW`, `PR`, `RT`) | `roc/harness/{llm,llm_router,prompts,oracle}` | P4 |
| Workflow graph (`G`, `RUN`) | `roc/graph/`, `roc/runtime/runner.py` | P5 |
| Durable state, approval, crash-resume | `roc/runtime/runner.py` (checkpointer, `decide`/`resume`), `roc/runtime/crash.py` | P6 |
| Memory + context (`MEM`, `CTX`) | `roc/harness/memory/`, `roc/harness/context/` | P7 |
| Self-healing (`FI` wired in) | `roc/harness/healing/{retry,breaker,repair,corrupt}.py` | P8 |
| Prompts v2, observability, evaluation | `prompts/*/v2.yaml`, `roc/eval/{traces,matrix,stats,report,gate}.py` | P9 |
| Ops Console (`API`) | `roc/api/`, `console/` | P10 |

## Workflow graph

```mermaid
flowchart TD
  S([START]) --> intake --> gather_evidence --> recall_memory --> diagnose
  diagnose -- confident --> plan
  diagnose -- UNKNOWN or low confidence --> escalate
  plan --> validate_plan
  validate_plan -- valid --> approval_gate
  validate_plan -- invalid, attempts left --> plan
  validate_plan -- invalid, exhausted --> escalate
  approval_gate -- approved --> execute
  approval_gate -- rejected, attempts left --> plan
  approval_gate -- rejected, exhausted --> escalate
  execute -- all steps ok --> verify
  execute -- precondition timeout, write failed, HALT --> escalate
  verify -- passed --> write_report
  verify -- failed, attempts left --> gather_evidence
  verify -- failed, exhausted --> escalate
  escalate --> write_report --> E([END])
  fail --> E
```

Healing **off**: any tool or LLM error in any node routes to `fail` (status `FAILED`).
Healing **on**: errors route to recovery (retry → breaker → repair → fallback, in that
order — ADR 0007) or to `escalate` with a typed `EscalationReason` when recovery is
exhausted. `roc graph draw` exports this diagram from the compiled graph (`docs/graph.mmd`).

## Run lifecycle

1. `Runner.start(run_cfg)` creates the `runs` row, the run's mock world and the thread; it
   invokes the graph with `durability="sync"` (every node's write survives a crash the
   instant it commits — ADR 0001).
2. The graph pauses in `approval_gate` via `interrupt()`. The approval request is already
   persisted in `harness.db` *before* the interrupt is raised (ADR 0002/0003).
3. A human approves (CLI `roc approve`/`roc reject`, or the console's Approvals inbox) →
   the decision is written to the `approvals` table **first** → the runner resumes with
   `Command(resume=decision)`.
4. If the process dies anywhere — crash, kill, `roc serve` restart — `roc resume
   <thread_id>` (or, for the API, the startup recovery sweep) continues from the last
   checkpoint. Approval is not asked again (the decision is already in the DB — ADR 0003).
   Writes are not repeated (idempotency keys + the `action_log` intent log).

Proven by `make test-crash` (CR1–CR5: crash before/during/after a write, before/after an
approval decision, after the report — 5/5, zero repeated side effects) and, for the API
specifically, a real subprocess crash at `CR2` followed by a second process's startup
sweep completing the run with no `roc resume` call at all.

## Runtime storage (`var/`)

```
var/
  checkpoints.db             LangGraph SqliteSaver                           (P6)
  harness.db                 runs, incidents, approvals, action_log, audit_events  (P3)
  chroma/                    long-term memory (persistent client)            (P7)
  runs/<run_id>/world.db     one mock world per run (sim clock, jobs, files, side_effects …)  (P2)
  reports/<incident_id>.md   incident report (+ .json)                       (P5)
  traces/<run_id>.jsonl      span export (completeness proof, no Phoenix needed)  (P9)
  eval/<run_set_id>/         runs.jsonl, summary.json, matrix.md, media/     (P9)
  crash/                     crash-point markers                             (P6)
  HALT                       kill switch (presence blocks every write)       (P3)
```

Gitignored; `ROC_VAR_DIR` overrides the root; every test uses `tmp_path`, never `var/`
(I10). None of this is designed for multi-tenant or networked storage — see "Deployment"
below.

## Engineering invariants (§6) — status at `v1.0`

| ID | Invariant | Status |
|---|---|---|
| I1 | Tools only via `ToolExecutor`; LLM only via `LLMGateway` | **Enforced**: `roc/harness/executor.py`/`llm.py` are the only callers of `roc.mockenv`/`litellm`; AST invariant test (`test_i1_runner_invoked_only_inside_executor`) plus `make check`'s import-boundary check. |
| I2 | No WRITE without an approved, hash-bound approval | **Enforced**: `ToolExecutor.execute_write` checks `ApprovalsStore.is_approved(action_hash)` before every write; invariant tests cover unapproved/approved/tampered-hash paths. |
| I3 | Every WRITE carries a deterministic idempotency key | **Enforced**: `World.apply_write` + `side_effects.idempotency_key UNIQUE`, checked again at the executor via `action_log`; crash-resume tests assert exactly one side effect per key across a crash+rerun. |
| I4 | Nothing non-idempotent before `interrupt()`; only `HarnessError` is caught | **Enforced**: `approval_gate` is the only `interrupt()` call site; nodes catch `HarnessError` only, so `GraphInterrupt` always propagates — AST-checked. |
| I5 | Graph state is JSON-only | **Enforced** (ADR 0001): `IncidentState` is a `TypedDict` of dict/list/str/int/float/bool/None; Pydantic models are validated at node boundaries and dumped back to plain dicts before returning. |
| I6 | No `time.sleep` in `src/roc` | **Enforced by construction** (ADR 0004): `SimClock` is the only time mechanism — simulated job/tool latency, tenacity's retry back-off (`sleep=clock.sleep`), everything. AST-checked by `make check`. |
| I7 | Fault decisions are a pure function of `(seed, run_key, target, call_index, profile)` | **Enforced**: `roc/mockenv/faults.py::FaultInjector`; determinism + rate tests (0.2979 over 10k draws at a 0.30 target). |
| I8 | Logs and tool output are untrusted data, never instructions | **Enforced in prompts and data**: every prompt delimits log/tool text as data; S20 plants a prompt-injection line in a log and the plan validator rejects the forbidden tools it asks for regardless. |
| I9 | The `approvals` table is the source of truth for decisions | **Enforced** (ADR 0003): `ApprovalsStore.record_decision` is the only place a decision is written; the runner always resumes from the DB's decision, never from what it was handed. |
| I10 | Eval runs are isolated (own world, ephemeral memory, unique thread) | **Enforced**: `roc/eval/matrix.py::run_matrix` gives every run its own `var_dir`/`run_id`/`thread_id`; memory uses `LongTermMemory.ephemeral` per run. |
| I11 | Every run traced; traceable audit events carry trace/span ids; flushed at run end | **Enforced** (ADR 0005 — dual JSONL + Phoenix export; ADR 0008 — every `traceable=1` audit event is emitted inside the span carrying its `roc.event_id`): `tool.call`/`tool.attempt`, `llm.call`, `approval.request`/`approval.decision`, `action.execute`, `verify.check`, `report.write`, plus `escalated` on its `node.escalate` span. `roc/eval/traces.py::check_run` cross-checks spans against the audit log (26/26 events on a real S01 run; 80/80 runs on `rs-v1-final-3`) and `roc eval gate` enforces 1.0. The link holds in both directions: each row also stores the `trace_id`/`span_id` of the span it was emitted inside (`audit.emit` reads them from the current span — `1.0.2`; they were NULL on every row before that). Was a measured 17/26 gap through `v1.0`. |
| I12 | `data/scenarios`, `data/runbooks`, `data/memory_seed` frozen after P2 | **Enforced**: `.claude/hooks/protect-frozen.sh` blocks any edit once `data/.frozen` exists (created at the Gate P2 sign-off). |
| I13 | `var/HALT` blocks every write | **Enforced**: checked inside `ToolExecutor.execute_write`; `roc halt`/`roc unhalt` (CLI) and `GET/PUT /api/admin/halt` (console) both just create/remove the marker file. |
| I14 | Routing functions are pure and unit-tested | **Enforced**: `roc/graph/routing.py` takes only `IncidentState` in, a next-node string out; `tests/unit/graph/test_routing.py` covers every branch. |

## Deployment shape (as built, and what changes to put it on the web)

`roc serve` binds `127.0.0.1` only (§9.14.2) — a deliberate, spec'd choice for a tool meant
to run on an engineer's own laptop next to a terminal, not a hosted multi-user service.
State lives in local SQLite files and a local Chroma directory under `var/`, with no
multi-tenant isolation beyond I10's per-*run* isolation (every run, not every *user*, gets
its own world). Putting a reachable instance on the web — even for a free demo — needs,
at minimum: rebinding to `0.0.0.0` (or a reverse proxy) with a host that supports
WebSocket/SSE, a persistent volume for `var/`, and a choice of `ROC_LLM_MODE` (`oracle`/
`mock` keep it free and keyless; `live` needs real provider keys and incurs cost). None of
that is built — it is new scope beyond this plan's P0–P11, by design.
