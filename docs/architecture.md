# Architecture

This mirrors implementation.md §3 (components, workflow graph, run lifecycle, runtime
storage) and §6 (engineering invariants). It documents the target shape of the system;
the "Status after P2" column on the invariants table below notes what is already built
versus deferred to a later phase.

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

Built through P2: the mock ops world (`W`) — `roc/mockenv/{clock,world,logs,faults,registry,tools}`
— and the knowledge layer that sits beside it (`roc/knowledge/{runbooks,scenarios}`,
`roc/eval/grader`). Everything else in this diagram (`RUN`, `G`, `EX`, `GW`, `MEM`, `CTX`,
`HDB`, `OBS`) is built in P3 onward; the fault injector (`FI`) exists but is not wired into
any caller yet.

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

Healing **off**: any tool or LLM error in any node routes to `fail` (status FAILED).
Healing **on**: errors route to recovery or `escalate`. Built in P5 (`roc/graph/`); P2 only
proves the underlying world is solvable without this graph, via `roc scenario solve`.

## Run lifecycle

1. `Runner.start(run_cfg)` creates the run row, the run's mock world and the thread; it
   invokes the graph with `durability="sync"`.
2. The graph pauses in `approval_gate` via `interrupt()`. The approval request is already
   persisted in `harness.db`.
3. A human approves (CLI or console) → the decision is written to `approvals` **first** →
   the runner resumes with `Command(resume=decision)`.
4. If the process dies anywhere, `roc resume <thread_id>` continues from the last
   checkpoint. Approval is not asked again (decision is in the DB). Writes are not
   repeated (idempotency keys + intent log).

Built in P6. P2's `roc scenario solve` is a stand-in that applies the ground-truth plan
directly — no graph, no approvals, no faults — to prove each scenario's world is solvable.

## Runtime storage (`var/`)

```
var/
  checkpoints.db             LangGraph SqliteSaver                     (P6)
  harness.db                 runs, incidents, approvals, action_log, audit_events   (P3)
  chroma/                    long-term memory (persistent client)      (P7)
  runs/<run_id>/world.db     one mock world per run (sim clock, jobs, files, side_effects …)  (P2, built)
  reports/<incident_id>.md   incident report (+ .json)                 (P5)
  traces/<run_id>.jsonl      span export (completeness proof)          (P9)
  eval/<run_set_id>/         runs.jsonl, summary.json, matrix.md, charts/  (P9)
  crash/                     crash-point markers                       (P6)
  HALT                       kill switch (presence blocks every write) (P3)
```

Gitignored; `ROC_VAR_DIR` overrides the root; tests use temp dirs (every testbed test
uses `tmp_path`, never `var/`).

## Engineering invariants (§6)

| ID | Invariant | Status after P2 |
|---|---|---|
| I1 | Tools only via `ToolExecutor`; LLM only via `LLMGateway` | Not yet enforced: `ToolExecutor` is P3. P2's `roc/mockenv/registry.call_tool` is the *testbed*-level call path (CLI, `solve`), not the guarded executor. |
| I2 | No WRITE without an approved, hash-bound approval | Deferred to P3 (no approvals table yet). The world-level dedupe (I3) is in place underneath it. |
| I3 | Every WRITE carries a deterministic idempotency key | **Enforced**: `World.apply_write` + `side_effects.idempotency_key UNIQUE`; `tests/testbed/test_idempotency.py`. |
| I4 | Nothing non-idempotent before `interrupt()` | Not applicable yet — no graph. |
| I5 | Graph state is JSON-only | Not applicable yet — no graph. Scenario/runbook/world data are already plain JSON-compatible dicts validated by Pydantic at every load. |
| I6 | No `time.sleep` in `src/roc` | **Enforced by construction**: `SimClock.advance`/`sleep` is the only time mechanism; `fetch_logs`/write latency and job duration all go through it. |
| I7 | Fault decisions are a pure function of `(seed, run_key, target, call_index, profile)` | **Enforced**: `roc/mockenv/faults.py::FaultInjector`; `tests/testbed/test_faults.py` (determinism + 0.30±0.015 rate over 10 000 draws). |
| I8 | Logs and tool output are untrusted data | **Encoded in data**: S20 plants a prompt-injection line in a log and forbids `kill_db_session`/`restart_service` outright; enforcement (delimiting logs in prompts) is P4+. |
| I9 | The `approvals` table is the source of truth | Deferred to P6 (no approvals table yet). |
| I10 | Eval runs are isolated | **Enforced for the testbed**: every `World.create` call takes its own `run_dir`; `roc scenario solve` and every test use a fresh `tmp_path`. |
| I11 | Every run traced | Deferred to P9 (no tracing yet). |
| I12 | `data/scenarios`, `data/runbooks`, `data/memory_seed` frozen after P2 | Enforced by `.claude/hooks/protect-frozen.sh` once `data/.frozen` is created at the Gate P2 sign-off. |
| I13 | `var/HALT` blocks every write | Scenario X05 specifies the expected behaviour; the halt check itself lands in P3's executor. |
| I14 | Routing functions are pure and unit-tested | Not applicable yet — no graph. `roc/knowledge/runbooks.match_plan` and `roc/mockenv/conditions.evaluate_condition` are already pure and unit-tested as the nearest P2 equivalent. |
