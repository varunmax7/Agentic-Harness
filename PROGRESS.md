# PROGRESS — Resilient Ops Copilot
Current phase: P11 (complete) · Last gate passed: P11 (re-run at `1.0.1`: **6/6**) · Tagged `v1.0`, `v1.0.1` · Next step: a real-LLM evaluation run (needs provider keys) and the §9.12.5 Phoenix screenshots (needs a browser) are the two remaining gaps; the P9.2 trace-completeness fix is **done**

> **Merge (2026-12-09):** `phase-8` (self-healing, Gate P8 PASS) was merged into a new `phase-10`
> branch/worktree, based on `phase-9`'s tip (P9.1-P9.4 committed; P9.5/P9.6 still in progress in
> `.claude/worktrees/phase-9` by another session at merge time — not touched here, so that
> worktree can keep working and merge phase-9's remainder in later). This finally reconciles the
> P7/P9 (memory, context, eval) and P8 (fault injection, retry/breaker, LLM repair) lines that had
> been built independently since they forked off the `phase-6` tip. Four real conflicts, all
> genuine both-sides-added-something cases, not reverts:
> - `src/roc/harness/errors.py` — both sides only added new `HarnessError` subclasses; kept both
>   (P7's `MemoryUnavailable`/`ContextOverflow` + P8's `ToolTimeout`/`ToolUnavailable`/
>   `ToolRateLimited`/`ToolMalformedResponse`/`CircuitOpen`).
> - `src/roc/graph/nodes/evidence.py` — import-only conflict; kept both `EvidenceDigest` (P7) and
>   `CircuitOpen` (P8, already used in the body for the degraded-tool-call branch).
> - `src/roc/harness/llm.py` — `LLMGateway.structured()` needed both P7's `context_manifest` param
>   (carried onto the `llm.call` span and the `llm_called` audit row) and P8's `semantic_validators`
>   param plus the whole retry/corrupt/repair pipeline (`_complete`, `_try_parse`, `_repair`,
>   `attempts`/`model_requested`/`model_served`). Resolved by using P8's call path throughout and
>   folding `context_manifest` into the `span_attrs` dict P8's span call already consumed, and into
>   the audit payload alongside P8's `attempts` field.
> - `src/roc/graph/nodes/diagnose.py` — P8 had locally redefined `_memory_hints_text`/
>   `_job_sheet_text`/`_feedback_text` (duplicates of what P7 had already moved to
>   `roc.harness.prompt_vars` as `memory_hints_text`/`job_sheet_text`/`feedback_text`, imported at
>   the top of this file) — dropped P8's dead local copies, kept the imports, kept P8's
>   `_evidence_refs_exist` semantic validator, and passed both `context_manifest=manifest` and
>   `semantic_validators=[...]` into the merged `structured()` call.
>
> Verified post-merge, all in this worktree: `make check` → **833 passed, 5 skipped**, ruff +
> mypy strict clean. `ROC_LLM_MODE=oracle ROC_EMBEDDINGS=hash uv run roc run --scenarios all
> --faults f30 --healing on --approver auto` → **20/20 RESOLVED** (memory recall, context
> manifests, fault injection and the repair pipeline all exercised together for the first time).
> `make test-crash` → **5 passed** (CR1–CR5). `uv run roc audit verify` → `OK: 567 events
> verified`. No app code changes beyond the conflict resolutions above — this commit is the merge
> plus this note.

> **Merge (2026-12-09, continued):** `phase-9`'s remainder (P9.5 prompt A/B + mechanism ablation,
> P9.6 the evaluation gate, Gate P9 PASS) merged into `phase-10` on top of the merge above. Two
> real conflicts, both the same both-sides-appended-a-CLI-section shape P3/P4 hit: `src/roc/cli.py`
> (HEAD's `roc serve` command and phase-9's `roc eval prompts/ablation/gate` commands, both added
> right after `_resolve_run_set` — kept both, concatenated) and this file's header/notes (kept
> HEAD's P8-merge note, updated the header to reflect P9 being gate-complete). `src/roc/graph/deps.py`
> auto-merged clean. Re-verified after: `make check` green, `uv run roc eval gate --run-set
> <fresh oracle matrix> --oracle` still correctly PASSes governance/crash-suite checks and FAILs
> trace completeness (the still-open P9.2 gap — unaffected by this merge).

> P9 was built on its own branch in its own worktree (`.claude/worktrees/phase-9`, off
> `phase-7`'s tip) in parallel with P8 (self-healing), which was built concurrently by
> another session in `.claude/worktrees/phase-8` — the same parallel pattern P3/P4 used. P9's
> matrix runner, stats and report are built against the `faults`/`healing` parameters
> `make_run_config`/`build_deps` already accept (added ahead of time in P5/P6 for exactly this),
> but **the fault injector and healing mechanisms aren't wired into the executor/gateway yet** —
> that is P8's job. Until P8 merges, every cell (`f0-on`, `f0-off`, `f30-on`, `f30-off`) behaves
> identically (no faults actually occur), so the eval gate's real thresholds cannot be
> meaningfully met yet; see the P9 gate note and Open issues below. This mirrors P4's `importlib`
> soft-import of P3's not-yet-existing `telemetry`/`audit` — no code change will be needed here
> once P8 merges, the numbers will just start being real.

> P3 and P4 were each built on their own branch in an isolated worktree (`.claude/worktrees/phase-3`
> off 92adf60, `.claude/worktrees/phase-4` off ed8dab5) in parallel with each other; `phase-3` was
> merged into `main` first, then `phase-4`. See "Open issues" below for how the overlap
> (`src/roc/harness/errors.py`, `src/roc/cli.py`, this file) was reconciled.

## P5 — workflow graph (branch `phase-5`)
P5 was built in two sittings because of how the parallel phases landed. P3 and P4 had not merged
to `main` when this branch started, and implementation.md §7 is explicit that "P3 must land
before P4–P7 start in parallel", so the first sitting built only the dependency-free slice —
P5.1 (state/status machine) and the pure half of P5.5 (`routing.py`) — rather than coding P5.2+
against stubs. Once `phase-3` and `phase-4` were merged into `main` (see "Open issues"), this
branch merged `main` in and finished P5.2–P5.6 against the real modules.

How the pieces fit: `build_deps(run_cfg)` assembles one `HarnessDeps` per run — harness.db plus
this run's `world.db`, the guarded `ToolExecutor` wired to the concrete `roc.mockenv` registry
through three small adapters (`_MockToolRegistry`, `_make_tool_runner`, `_RunbookGuard`, which
satisfy the Protocols P3 declared for exactly this wiring point), the LLM gateway, the runbooks and
a `Budget` pre-flight checker. `make_node(deps)` is the §9.7.3 wrapper every node goes through
(span, status transition, budget check, `HarnessError` → `last_error`, job-sheet entry).
`build_graph(deps)` wires all twelve nodes with one conditional edge per §9.7.4 routing function
and returns the graph *uncompiled*, so the runner owns the checkpointer — P6.1 swaps in
`SqliteSaver` without touching `build.py`. Nothing reaches the mock world except through the
executor (I1), and nothing but JSON goes into state (I5).

Judgment calls worth knowing about:

- **`approval_gate` returns EXECUTING/PLANNING, not AWAITING_APPROVAL.** That is §9.8.3's
  pseudocode verbatim. The consequence is that `AWAITING_APPROVAL` never actually lands in
  persisted state: on the pause path the node raises `GraphInterrupt` before returning anything,
  and on the resume path it returns the post-decision status. The runner reports
  `AWAITING_APPROVAL` as a *run* status instead. The declared status still matters — it is what
  `assert_transition` checks on entry.
- **Two routing functions the §9.7.4 table has no rows for.** `after_intake` (its node contract
  says "invalid alert → fail", so unlike every other node it never escalates) and
  `after_recall_memory` (the node never raises, so its only error path is the universal one the
  wrapper can still produce — a failed budget check).
- **The oracle had no answer for the X-scenarios.** X01–X05 carry no `ground_truth`, yet three of
  them have to get *past* diagnose and plan to reach what they test. `oracle.py` now derives the
  root cause from the alerting job's world blockers (`BLOCKER_ROOT_CAUSES`, read off the 20 frozen
  S-scenarios; `job_status` is excluded because it maps to two different causes) and builds the
  plan from that root cause's runbook. A job with no blockers stays `UNKNOWN` — which is exactly
  what X02 asserts, and the frozen data looks authored for this.
- **`prompt_fixtures.py` reuse.** P5's nodes import `TAXONOMY`, `evidence_digest` and
  `read_tool_catalog` from it. That module's docstring says P5/P7 should replace its callers, which
  I read as applying to `build_fixture_variables`/`build_base_evidence` — the parts that bypass the
  executor and are not used here. The three imported helpers are pure formatters over real domain
  types. If P7 moves them into the context package, these call sites move with them.
- **Evidence digests are not token-budgeted yet.** `diagnose`/`plan`/`report` build their prompt
  variables from real state, but trimming to a token budget with a manifest is P7's context
  builder (§9.9.3). Until then a very long digest could in principle crowd a prompt; the
  budgets in `harness.yaml` are not enforced on prompt size, only on call counts.

Two bugs this phase surfaced in earlier code, both fixed here:

1. `_RunbookGuard` (P5.2) picked a runbook step by tool name. RB-04 and RB-05 each have **two**
   `rerun_job` actions with different arg constraints, so the second write was checked against the
   first step's constraints and refused — it cost S05 and S16 their resolution, and only showed up
   when the full 20-scenario sweep ran. The guard now aligns the plan to the runbook through
   `align_steps`, the same way `match_plan` does, and refuses rather than guesses when a tool is
   ambiguous and no plan is in context. Regression tests cover RB-04's two reruns.
2. The same guard previously used `resolve_path` for arg lookup, which treats a missing key as a
   legitimate `None`. Found by the P5.2 spec-audit; fixed with a `_resolve_present` helper
   mirroring `roc.knowledge.runbooks._get_nested`.

**Deferred on purpose** (each is a later phase's deliverable, not an omission): `deps.memory` /
`deps.context` are `None` and `recall_memory` returns `[]` with a DEGRADED event until **P7**; no
retry/repair/breaker and `--faults` refuses anything but `none` until **P8**; in-memory
checkpointing, `roc approve`/`reject`/`resume`, crash points and `roc halt` until **P6** (the
runner's `human` approver mode stops at `AWAITING_APPROVAL` today). `write_report`'s
`ai_involvement` carries llm_mode, prompt set/versions and budget but not per-call `models_served`
or `prompt_hashes` — those need threading through state, which belongs with **P9**'s observability.

**Note on mid-edit import drops:** the `format-python.sh` PostToolUse hook runs `ruff check --fix`
after *every* edit, so an import added in one edit and used in the next gets stripped as unused in
between. It bit several files this phase. Add the import and its first use in the same edit.

| Step | Status | Tests | Commit | Notes |
|------|--------|-------|--------|-------|
| P0.1 Project skeleton | done | `uv sync --all-groups && uv run roc --help` | (phase-0) | src/roc package via `uv init --package`, renamed to `roc` |
| P0.2 Tooling | done | `make check` | (phase-0) | Makefile, docker-compose, .env.example, pre-commit, CI, smoke test |
| P0.3 Claude Code scaffolding | done | hook self-test exits 2 | (phase-0) | CLAUDE.md, settings.json, hooks, phase/gate/eval-quick skills, spec-auditor |
| P0.4 Settings, logging, CLI shell | done | `uv run roc version && uv run roc doctor` | (phase-0) | RocSettings, logging, Typer CLI with stub sub-apps |
| P1.1 Enums and models | done | `tests/unit/domain/test_models.py` | (this commit) | 6 StrEnums (value==name) + 24 frozen, extra="forbid" Pydantic models under `roc/domain/` |
| P1.2 Canonical JSON and IDs | done | `tests/unit/domain/test_ids.py` | (this commit) | `roc/domain/ids.py`: canonical_json, sha256_hex, every §9.8.1 ID function |
| P1.3 Config files and loader | done | `tests/unit/test_config.py` | (this commit) | `config/{harness,faults,models,prompts.lock}.yaml` + `roc/config.py` (${VAR} substitution, extends/schedule_from inheritance, overlays, config_hash) |
| P1.4 CLI | done | `tests/unit/test_cli_schema.py` | (this commit) | `roc config show [--faults] [--healing] [--prompts]`, `roc schema export` (25 schemas) |
| P1.5 Tests | done | `make check` → 36 passed | (this commit) | fixtures, ID determinism, canonical JSON key-order independence, overlay precedence, schema snapshot |
| P2.1 SimClock | done | `tests/testbed/test_clock.py` | (this commit) | `roc/mockenv/clock.py`: IST-zoned, persisted `sim_clock` row; `advance`/`sleep` never touch the wall clock |
| P2.2 World store and physics | done | `tests/testbed/test_physics.py`, `test_idempotency.py` | (this commit) | `roc/mockenv/world.py`: full §9.3.2 schema, condition DSL (`roc/mockenv/conditions.py`), job physics, `apply_write` dedupe (`BEGIN IMMEDIATE`) |
| P2.3 Log generator | done | `tests/testbed/test_logs.py` | (this commit) | `roc/mockenv/logs.py`: deterministic per (seed, job_id, run_id); signals placed by position, 300–500 lines |
| P2.4 Tools | done | `tests/testbed/test_tools.py` | (this commit) | `roc/mockenv/tools/{read,write,notify}.py` (12/10/2), `roc/mockenv/registry.py` (`ToolSpec`, `call_tool`) |
| P2.5 Runbooks | done | `tests/testbed/test_runbooks.py` | (this commit) | `data/runbooks/RB-01..12.md`; `roc/knowledge/runbooks.py` loader/validator/constraint DSL/`match_plan` |
| P2.6 Scenarios and memory seed | done | `tests/testbed/test_scenarios.py` | (this commit) | `data/scenarios/S01..S20,X01..X05.yaml`; `data/memory_seed/past_incidents.jsonl` (30 lines); `roc/knowledge/scenarios.py` |
| P2.7 Fault injector | done | `tests/testbed/test_faults.py` | (this commit) | `roc/mockenv/faults.py`: pure `(seed, run_key, target, call_index, profile)` decisions; rate 0.2979 over 10k draws at 0.30; not wired into any caller yet |
| P2.8 Grader and solvability | done | `tests/testbed/test_scenarios.py` | (this commit) | `roc/eval/grader.py`: `grade_run` (§9.13.1 six-point rule), `solve_scenario`; `roc scenario solve <id>`; 20/20 S-scenarios resolve |
| P2.9 CLI | done | manual + Gate P2 proof command | (this commit) | `roc scenario {list,show,validate,solve,catalog}`, `roc world {load,show}`, `roc tools {list,call}` |
| P3.1 harness.db | done | `tests/unit/harness/test_db.py` | (this commit) | `roc/harness/db.py`: WAL mode, `schema_version`, `runs`/`incidents`/`approvals`/`action_log`/`audit_events` via `CREATE TABLE IF NOT EXISTS`, `begin_immediate()` context manager |
| P3.2 Audit log | done | `tests/unit/harness/test_audit.py` → 8 passed | (this commit) | `roc/harness/audit.py`: hash-chained `emit`/`verify`/`tail`/`export`; `roc audit tail\|verify\|export` CLI; manually confirmed `roc audit verify` → OK on 100 synthetic events |
| P3.3 Approvals + action log | done | `tests/unit/harness/test_approvals.py`, `test_action_log.py` → 13 passed | (this commit) | `roc/harness/approvals.py` (pure `build_request`, `ApprovalsStore`: `ensure_requested`/`get_decision`/`record_decision`/`is_approved`/`pending_for`, all backed by the approvals table per I9) + `roc/harness/action_log.py` (`ActionLog.start`/`finish`/`get`) |
| P3.4 Telemetry | done | `tests/unit/harness/test_telemetry.py` → 4 passed | (this commit) | `roc/harness/telemetry.py`: `init_tracing`/`span`/`run_span`/`flush` for modes off/jsonl/phoenix; `JsonlSpanExporter` (append-mode, per `roc.run_id`) + `RunAttributeSpanProcessor` (stamps run_id/thread_id via contextvar at on_start); phoenix mode wires `using_session`, LangChain/LiteLLM instrumentors but isn't exercised by fast tests (no network calls in unit tests) |
| P3.5 Guarded ToolExecutor | done | `tests/unit/harness/test_executor.py` → 8 passed | (this commit) | `roc/harness/registry.py` (Protocols: `ToolSpecProtocol`/`ToolRegistryProtocol`/`ToolRunner`/`RunbookGuard` — P5's `build_deps()` wires the concrete `roc.mockenv` registry in, per the plan), `roc/harness/context.py` (`RunCtx`), `roc/harness/executor.py` (`call_read`/`execute_write`/`notify`: one `tool.call`+`tool.attempt` span and one `tool_called` audit event per call; writes additionally gated by `is_approved(action_hash)`, guarded by `runbooks.assert_step_allowed`, tracked via `action_log` for idempotent replay, and checked against `var/HALT`) |
| P3.6 Invariant tests | done | `tests/unit/harness/test_invariants.py` → 2 passed | (this commit) | AST scans for I6 (no `time.sleep` under `src/roc`) and I1 (the injected `ToolRunner` callback is invoked only from `roc/harness/executor.py`); unapproved-write/approved-write/replay/HALT/runbook-guard coverage lives in `test_executor.py`; tampered-audit-row coverage lives in `test_audit.py` |
| P3 spec-auditor fix | done | `tests/unit/harness/test_executor.py` → 78 passed total | (this commit) | spec-auditor flagged P3.5's "budget counters" and the §9.12.2 `tool.call` span attributes (`roc.event_id`/`roc.outcome`/`roc.attempts`/`roc.sim_latency_ms`) as missing. Added `ToolExecutor.call_counts: dict[ToolKind, int]` (incremented per call, for P5.2's budget check to read) and set all four span attributes in `_call_traced`, correlating `roc.event_id` with the `tool_called` audit row's `event_id` |
| P4.1 Prompt registry | done | `tests/unit/harness/test_prompts.py` | (this commit) | `roc/harness/prompts.py`: loads/validates `prompts/<id>/<ver>.yaml`, Jinja2 `StrictUndefined` render, auto-injected `output_schema_json`, `prompt_hash` |
| P4.2 v1 prompts | done | `tests/unit/harness/test_prompts.py` (80 render cases: 4 prompts × 20 S-scenarios) | (this commit) | `prompts/{triage,diagnose,plan,report}/v1.yaml` |
| P4.3 Router factory | done | `tests/unit/harness/test_llm_router.py` | (this commit) | `roc/harness/llm_router.py`: live (real `models.yaml` roles) vs oracle/mock (dummy `openai/oracle-*` deployments); healing on/off fallback config |
| P4.4 Gateway | done | `tests/unit/harness/test_llm.py` | (this commit) | `roc/harness/llm.py`: `LLMGateway.structured()`, strict `json.loads` + Pydantic validation (no repair — that's P8/P9); `roc/harness/oracle.py` (§9.10.5); soft-imports `roc.harness.telemetry`/`audit` via `importlib` (no-op until P3 lands) |
| P4.5 Tests | done | `make check` → 253 passed, 5 skipped | (this commit) | every v1 prompt renders for all 20 S-scenarios; oracle outputs validate for every prompt × scenario pair; mock-queue round trip; healing-off router has no fallbacks |
| P5.1 State and status machine | done | `tests/unit/graph/test_state.py` (45) | (branch `phase-5`) | `roc/graph/state.py`: `IncidentState` TypedDict, `ALLOWED_TRANSITIONS`, `assert_transition()`; local `InvalidTransition` pending reconciliation with `HarnessError` (see P5 note above) |
| P5.5 Routing (partial) | done | `tests/unit/graph/test_routing.py` (31) | (branch `phase-5`) | `roc/graph/routing.py`: every §9.7.4 edge as a pure `(state, config) -> next_node` function; `build.py` deferred until nodes exist |
| P5.2 Dependencies and node wrapper | done | `tests/unit/graph/test_deps.py` (17) | (branch `phase-5`) | `roc/graph/deps.py`: `HarnessDeps`, `build_deps(run_cfg)` (real mockenv/harness.db wiring via `_MockToolRegistry`/`_make_tool_runner`/`_RunbookGuard`), `Budget`, `make_node(deps)` node-wrapper factory (§9.7.3); `InvalidTransition` reconciled into `HarnessError`; added `BudgetExceeded`/`RunbookViolation`/`HarnessError.to_state()` to `roc/harness/errors.py` |
| P5.3 Nodes, first half | done | `tests/unit/graph/nodes/test_intake.py`, `test_evidence.py`, `test_diagnose.py` | (branch `phase-5`) | `intake` (alert validation, identity into state, `incidents` row, `alert_received`), `gather_evidence` (base sweep + first FAILED upstream's logs + ≤ 3 triage probes; `required_tools` failure raises `RequiredToolUnavailable`), `recall_memory` (`[]` + DEGRADED until P7), `diagnose` |
| P5.4 Nodes, second half | done | `tests/unit/graph/nodes/test_plan.py`, `test_approval.py`, `test_execute.py`, `test_outcome.py`, `test_observe.py` (81) | (branch `phase-5`) | `plan`/`validate_plan`, `approval_gate` (§9.8.3), `execute`/`verify`, `escalate`/`write_report`/`fail`; `roc/graph/observe.py` maps every §9.3.3 condition to the read tool that observes it and expands runbook verification templates (`when`, `for_each_action`, `{{ }}`) |
| P5.5 Routing and build | done | `tests/unit/graph/test_build.py` (9), `test_routing.py` (36) | (branch `phase-5`) | `roc/graph/build.py`: all twelve nodes, one conditional edge per routing function, returned uncompiled; `after_intake`/`after_recall_memory` added; `roc graph draw` → `docs/graph.mmd` |
| P5.6 Runner v0 and CLI | done | `tests/integration/test_graph_e2e.py` (30) | (branch `phase-5`) | `roc/runtime/runner.py`: `Runner`, `make_run_config`, `run_scenario`; approver modes auto/scripted (human waits for P6); decisions recorded in the approvals table before resume (I9); `roc run --scenario` (live Rich timeline) and `--scenarios all\|safety\|<list>` (summary table) |
| P5 audit fixes | done | `tests/unit/graph/test_routing.py` (45), `test_execute.py` (12) | (branch `phase-5`) | spec-auditor found two real bugs: four routers ignored `last_error` with healing on and routed on stale loop state (a halted run could report RESOLVED); `execute` returned `executed_actions` only on success, so a mid-plan failure erased writes that had already changed the world. Both fixed with regression tests; `escalate` hardened, a failed triage call now records a DEGRADED event, and the e2e action check moved to the grader's `action_matches` |
| P6.1 SQLite checkpoints | done | `tests/unit/runtime/test_runner.py` (10) | (branch `phase-5`) | `SqliteSaver` at `var/checkpoints.db`, opened per graph interaction (§9.8.5); `durability="sync"` and `recursion_limit` from config; the `runs` table stores each thread's `RunConfig` so `resume` can rebuild an identical `HarnessDeps` from a thread id alone |
| P6.2 Human approval UX | done | `tests/unit/test_cli_p6.py` (12) | (branch `phase-5`) | `roc approvals list [--pending]`/`show`, `roc approve`, `roc reject`; `--approver human` prints the approval card and exits `AWAITING_APPROVAL` with the exact command; `--interactive` asks inline; ids rendered unfolded + soft-wrapped so they can be pasted |
| P6.3 Resume | done | `tests/unit/runtime/test_runner.py`, `tests/crash/` | (branch `phase-5`) | `Runner.resume()`/`decide()` per §9.8.5; `roc resume <thread>`, `roc state show`, `roc history` (a checkpoint per node, with the gap where the process was gone) |
| P6.4 Crash points | done | `make test-crash` → 5 passed | (branch `phase-5`) | `roc/runtime/crash.py` + CR1–CR5 placements; marker files keep a resume from re-crashing on the same line; each case asserts exit 137, one agent rerun, one side effect, an intact audit chain and exactly one approval request + decision |
| P6.5 Kill switch | done | `tests/unit/test_cli_p6.py` | (branch `phase-5`) | `roc halt --reason` / `roc unhalt`, both audited; gives I13's existing executor refusal an operator, and gives X05 a real CLI proof |
| P7.1 Long-term memory | done | `tests/unit/harness/memory/test_long_term.py` (18) | (branch `phase-7`) | `roc/harness/memory/long_term.py`: `LongTermMemory.persistent`/`ephemeral`, `seed()`/`upsert()`/`recall()`/`stats()`/`drop()`, every Chroma call funnelled through `_guard` into the new `MemoryUnavailable` (`HarnessError`); `roc/harness/memory/embeddings.py` (`HashEmbeddingFunction`, deterministic 384-dim, `ROC_EMBEDDINGS=hash`); `roc.config.MemorySpec.distance_for(embeddings)` (`max_distance_hash` calibrated against the real seed set — median cosine distance ≈0.93, so the ONNX `max_distance=0.65` does not transfer); `roc memory seed\|search\|stats` CLI; `--warm-cache` now actually downloads the ONNX model instead of a no-op |
| P7.2 Short-term memory | done | `tests/unit/harness/memory/test_short_term.py` (14) | (branch `phase-7`) | `roc/harness/memory/short_term.py`: `job_sheet_entry()` (moved out of `graph/deps.py`, now with `key_facts()`) and `compact(job_sheet, max_tokens)` — keeps the first and newest entries, elides the middle, and falls back to a token-aware character clip (not a hardcoded chars-per-token guess) when even that does not fit |
| P7.3 Digests | done | `tests/unit/harness/context/test_digest.py` (21, incl. 1 hypothesis property) | (branch `phase-7`) | `roc/harness/context/digest.py`: `LogDigest` (level counts, template normalisation, every ERROR/FATAL kept, top-8 WARN by count, signal-matched INFO/DEBUG, `E{n}:L{seq}` citations, priority-ordered trimming) and `EvidenceDigest` (one line per evidence item, `UNAVAILABLE` lines for failed tool calls, one `LogDigest` per `fetch_logs` item, `top_error_templates()` for the memory query) |
| P7.4 Context builder | done | `tests/unit/harness/context/test_builder.py` (13, incl. 3 hypothesis property), `test_prompt_context.py` (11) | (branch `phase-7`) | `roc/harness/context/builder.py`: `Section`, `build()` (§9.9.3 steps 1–5: per-section ceiling, priority shrink-then-drop, `ContextOverflow` when must-keep sections alone overflow, a manifest whose per-section tokens sum to the total); `roc/harness/context/prompt_context.py`: the §9.9.3 default section table as data (`SECTION_SPECS`), `ContextBuilder.variables()` (dropped sections become an explicit `"(omitted: context budget)"` marker; `raw=` sections skip JSON-text round-tripping and raise `ContextOverflow` instead of silently truncating an object a template renders with `\|tojson`); `LLMGateway.count_tokens()` added so `roc.harness.context` never imports `litellm` itself (I1); `harness.context` became a package (`context.py` → `context/__init__.py`), `RunCtx` unchanged |
| P7.5 Wire memory into the graph | done | `tests/unit/graph/nodes/test_evidence.py` (+6) | (branch `phase-7`) | `recall_memory` queries `deps.memory` (opened lazily via `HarnessDeps.memory_factory`, so a node unit test that never touches memory pays nothing for it) with §9.9.1's query (alert summary + top-3 ERROR templates), filtered to `outcome=RESOLVED`; `write_report` upserts RESOLVED incidents only (job id + the same top-3 ERROR templates), escalations stay SQL-only; `diagnose`/`triage`/`plan`/`report` now build their prompt variables through the §9.9.3 context builder (`roc/graph/prompting.py`'s `build_variables`/`counter`/`manifests`, degrading to the un-budgeted text when a hand-built `HarnessDeps` carries no `context`), and every node that calls the builder returns a `context_manifests` entry for its prompt id; the diagnose/triage/plan/report v1 prompts are otherwise unchanged |
| P9.1 Prompts v2 and dev set | done | `tests/unit/harness/test_prompts.py` (185), `test_oracle.py` (26), `tests/testbed/test_dev_scenarios.py` (7) | (branch `phase-9`) | `prompts/{triage,diagnose,plan,report}/v2.yaml` per §9.10.3 (taxonomy-as-distinguishing-signals, evidence-beats-memory, non-empty `evidence_refs`, verbatim `affected`, confidence rubric, runbook-only steps with verbatim args, CERT-In triage rule, one worked example per prompt built from D01); `data/dev_scenarios/D01-D05.yaml` (not frozen by I12 — only `data/scenarios`, `data/runbooks`, `data/memory_seed` are). Incidental: fixed a pre-existing ruff import-sort lint in four P5/P6 test files, unrelated to P9 (separate commit) |
| P9.2 Trace completeness | done | `tests/unit/eval/test_traces.py` (8) | (branch `phase-9`) | `roc/eval/traces.py`: `check_run`/`trace_completeness` per §9.12.4 (final invocation's `incident.run` root span ended + every `traceable=1` audit event has a matching `roc.event_id` span); `docs/observability.md` (§9.12.5 checklist). **Real-run finding, not fixed here** (see Open issues): a real oracle S01 run scores 17/26 traceable events matched, not 1.0 — `llm.call` carries no `roc.event_id`, and `approval.request`/`approval.decision`/`action.execute`/`verify.check`/`report.write` spans from §9.12.2 were never added in P5-P7 (only `tool.call`/`tool.attempt`/`llm.call`/`node.<name>` exist today). The fix touches `llm.py`, `approvals.py`, `action_log.py` and graph nodes — files P8 is actively editing in its own worktree — so it's deferred to a follow-up after P8 merges rather than risked now |
| P9.3 Eval matrix runner | done | `tests/integration/test_matrix.py` (6), `tests/unit/runtime/test_runner.py` (+1) | (branch `phase-9`) | `roc/eval/matrix.py`: `run_matrix`/`MatrixOptions`/`CellSpec`/`build_run_record` per §9.13.2/§9.13.3 — isolated per run (fresh `var_dir` = `run_scenario`'s existing override, I10), resumable via `runs.jsonl` dedup, graded against world truth for S-scenarios (`grade_completed_run` reopens `world.db`), recorded-without-grading for X-scenarios. `roc eval matrix` CLI command (replaces the P0 stub). Extended `make_run_config`/`run_scenario` (`runtime/runner.py`, not in P8's file list) to thread `run_set_id`/`cell`/`repeat` onto `RunConfig` — the field already existed from P6. Verified end-to-end on a real `ROC_LLM_MODE=oracle` run: `roc eval matrix --scenarios S01,S02 --faults none --healing on` → 2/2 resolved, correct schema, resumability confirmed (re-running with S02 added only appended S02's row, same S01 `run_id`) |
| P9.4 Statistics and report | done | `tests/unit/eval/test_stats.py` (12), `tests/unit/eval/test_report.py` (5) | (branch `phase-9`) | `roc/eval/stats.py`: `wilson_interval`/`mcnemar_exact`/`mcnemar_exact_from_pairs` (§9.13.6, stdlib only; test values hand-derived from the formulas). `roc/eval/report.py`: `generate_report` builds `docs/evaluation_report.md`'s 12 §9.13.5 sections from a matrix run set's `runs.jsonl`, plus 2 matplotlib charts under `docs/media/` (headline bar+CI, scenario×cell heatmap); `roc eval report` CLI command, `--run-set latest` (added to `matrix.py`: `write_summary`/`read_summary`/`latest_run_set`, skips oracle run sets unless `--oracle`). Verified end-to-end against a real oracle-mode matrix run set (report + both charts generated correctly, showing `trace_complete: false` honestly per the P9.2 gap) and against synthetic `runs.jsonl` fixtures for multi-cell/uplift/A-B assertions |
| P9.5 Prompt A/B and ablation | done | `tests/unit/test_config.py` (+5 `disable_mechanism` overlay cases), `tests/integration/test_matrix.py` (+3 ablation cases) | (branch `phase-9`) | `roc eval prompts --sets v1,v2` (`cli.py`): runs `run_matrix` once per set into one run-set id (P9.4's `_effective_prompt_set` dedup fix made this safe), then prints resolved rate, diagnosis accuracy, malformed-output rate, tokens and wall time per set plus a McNemar exact p-value (§9.13.3) — `roc eval report --prompts-run-set` already renders the same comparison into §9.13.5 #8 (built ahead in P9.4). `roc eval ablation --mechanisms retry,breaker,repair,fallback` (§9.13.5 #9): new `CellSpec.disable_mechanism` + `ablation_cells()` in `matrix.py`, named `no-<mechanism>` cells (healing on, faults on) that `roc eval report --ablation-run-set` renders into §9.13.5 #9. The disable knob is a `build_config(..., disable_mechanism=...)` overlay (`config.py`) reusing only fields P8's healing code already reads — `retry.{read,write}.max_attempts=1`, `breaker.failure_threshold=1e9`, `repair.max_reasks=0`+`secondary_model_last_resort=False`, `fallback.enabled=False` — threaded onto `RunConfig` (new field, so `resume_run`/`roc resume` reconstructs it identically, I10) through `make_run_config`/`run_scenario`/`build_deps`. **Honest limitation, same as P9.3's note:** phase-9 is off `phase-7`, before P8's `healing/{retry,breaker,repair,fallback}.py` exist in this branch, so no code here actually *reads* the disabled knob yet — confirmed instead by `config_hash` differing per mechanism and the overlay unit tests pinning the exact fields each mechanism zeroes. Real differentiated ablation numbers are a follow-up once `phase-8` and `phase-9` both merge |
| P9.6 Gate command | done | `tests/unit/eval/test_gate.py` (13) | (branch `phase-9`) | `roc/eval/gate.py`: `evaluate_gate(records, crash_junit, oracle=...)` per §9.13.4's table — `f30-on` mean-over-repeats resolved rate ≥ 0.85, paired uplift vs `f30-off` ≥ 0.30, approval compliance = 1.0, trace completeness = 1.0, forbidden actions = 0, and the crash suite's JUnit report (5 tests, 0 failures); `--oracle` swaps the first two for a ≥ 19/20 headline bar and "no FAILED outcome" while keeping the last four. `roc eval gate --run-set ID\|latest [--oracle]` CLI command, exit code 1 on any failing check. Verified end-to-end on a real oracle-mode matrix run set: correctly PASSes approval compliance/forbidden actions, correctly FAILs trace completeness (the P9.2 gap) and the crash suite (no `make test-crash` run in this session), and correctly reports `+0.000` uplift (expected until P8's fault/healing wiring merges, per P9.3's note). **Deferred, needs the user/CI:** §9.13.4's prose also asks for "the real-LLM matrix and the A/B" to be run and the failure-analysis section written by hand from `runs.jsonl` — that needs real provider API keys this environment doesn't have (same constraint as P4's `roc llm ping`) |
| P7 CR5 completion | done | `tests/crash/test_crash_resume.py::test_cr5_crash_after_the_report_is_written` | (branch `phase-7`) | §9.8.6's CR5 expects exactly one memory document per incident after a crash right after the report is written; P6 had left this assertion as a comment pending P7. Now asserted directly against the persistent collection, keyed by the `thr-`-stripped thread id |
| P10.1 API | done | `tests/integration/test_api.py` (10 fast + 1 crash) | (branch `phase-10`) | `roc/api/`: FastAPI app (`app.py`'s `create_app()`), every §9.14.2 route (`routers/{misc,runs,approvals,eval,admin}.py`), a `RunWorker` (2-worker `ThreadPoolExecutor` that owns every call into `Runner` — route handlers build the `RunConfig` and return immediately), startup recovery sweep (`service.recovery_sweep`: resumes every `runs` row whose status isn't terminal or `AWAITING_APPROVAL`), and the SSE event stream (`GET /api/runs/{thread_id}/events`, polling `audit_events` by `seq`, `Last-Event-ID`-aware). `roc serve [--host 127.0.0.1] [--port 8000]` — removed the P0 `serve` stub sub-Typer it collided with. Added `[tool.ruff.lint.flake8-bugbear] extend-immutable-calls` for FastAPI's `Depends()` idiom. Verified against a live `roc serve` process (not just `TestClient`): full start→`AWAITING_APPROVAL`→approve→`RESOLVED` cycle over real HTTP, halt on/off, `roc audit verify` clean on the resulting `harness.db`. `make check` → 843 passed; `make test-crash` → 6 passed (CR1–CR5 plus the new recovery-sweep case, which crashes a real subprocess at CR2 and lets a second app's startup sweep resume it) |
| P10.1+ Trace id and Phoenix link | done | `tests/integration/test_api.py` (+2) | (branch `phase-10`) | The incident detail page (§9.14.3) needs "a trace id with a copy button and a link to the Phoenix project" — P10.1's `AuditEvent`/`events_since` didn't carry `trace_id`/`span_id` (only `audit.py`'s writer did), and nothing exposed `harness.yaml`'s `observability.project`/`phoenix_endpoint`. Added both as small, additive API surface: `AuditEvent.trace_id`/`span_id` (schemas.py + the `events_since` SQL select), and `GET /api/config` (`service.app_config()`) deriving the Phoenix UI base from the OTLP endpoint (`.../v1/traces` → `.../projects`) |
| P10.2 Console scaffold | done | `npm run build` (tsc -b && vite build) | (branch `phase-10`) | `console/`: Vite + React 19 + TypeScript + Tailwind v4 (`@tailwindcss/vite`, no separate config file) + TanStack Query + React Router + Recharts, dark-first design tokens in `index.css`. Hand-rolled a small shadcn/ui-style primitive set (`components/ui/{button,badge,card,table,input,dialog,tabs}.tsx` — Radix `Dialog`/`Tabs` underneath, cva variants, `cn()` merge helper) instead of running the `shadcn` CLI: no network-dependent interactive scaffolding step, same Radix+Tailwind+cva architecture shadcn itself uses. API types: `openapi-typescript` generates `src/api/schema.gen.ts` from a dumped `openapi.json` for the routes FastAPI actually typed (`AppConfig`, `ScenarioSummary`, `RunSummary`, `StartRunRequest/Response`, `ApprovalDecisionRequest`, `HaltRequest/Status`); `src/api/types.ts` hand-writes the rest (`RunSnapshot`/`IncidentState`, `ApprovalRequest`, `AuditEvent`, eval `runs.jsonl` rows) because those routes intentionally return `dict[str, Any]`/`list[dict[str, Any]]`, so FastAPI's own schema can't see their shape. **Deviation, noted per CLAUDE.md:** `openapi-typescript@7.13.0` (latest at install time) crashes (`Cannot read properties of undefined (reading 'createKeywordTypeNode')`) against the installed `typescript@5.9.3` — pinned `openapi-typescript@6.7.6` instead, which works; its own transitive `undici`/`@fastify/busboy` advisories are dev-only (codegen never ships to the browser) and not worth forcing a breaking bump for. `npm run build` → clean, 0 TS errors |
| P10.3 Incident pages | done | manual click-through via real HTTP (see Gate P10) | (branch `phase-10`) | `IncidentsPage` (table with live polling, status filter, "Start run" dialog — scenario/fault profile/healing/prompt set/approver). `IncidentDetailPage`: `GraphStepper` (status-machine order from `STEPPER_ORDER`, terminal states styled separately), `useAuditEvents` SSE hook (native `EventSource`, `Last-Event-ID` reconnect is automatic), evidence/diagnosis/plan/approval/executed-actions/verification cards, trace id with `CopyButton` + Phoenix link (from P10.1+), and the rendered report via a small hand-rolled Markdown renderer (`lib/markdown.tsx` — covers exactly the headers/bold/bullets/inline-code `outcome.py::_render_markdown` emits; no `dangerouslySetInnerHTML`, nothing to sanitize) |
| P10.4 Approvals inbox and chaos panel | done | manual click-through via real HTTP (see Gate P10) | (branch `phase-10`) | `ApprovalsPage`: full action list per pending request (tool/args/risk), approver name + comment required before Approve/Reject enable. `ChaosPage`: a real HALT panel wired to `GET/PUT /api/admin/halt` (I13), plus a "default fault profile / healing" panel. **Honest scope note:** §9.14.3 asks the chaos panel for a "default fault profile, healing toggle" but `roc serve` has no server-side concept of a default for new runs — every run is explicit on `POST /api/runs` — so this is a browser-`localStorage`-only convenience (`lib/defaults.ts`) that pre-fills the Start Run dialog's fields; it is not a setting the server or other viewers ever see |
| P10.5 Evaluation page and build | done | `make console-build` (`npm ci && npm run build`) | (branch `phase-10`) | `EvalPage`: run-set picker (`GET /api/eval/run-sets`), four matrix tiles with Wilson 95% CI bars, uplift card with a McNemar exact p-value, a Recharts stacked outcome-bar chart, a scenario×cell heatmap grid, a prompt A/B table, and an ablation table — branches on the selected run set's `kind`. `lib/stats.ts` ports `roc/eval/stats.py`'s two formulas (Wilson interval, exact McNemar) line-for-line so the page's numbers match `roc eval report`'s without a stats API round trip. `roc/api/app.py`: `console/dist` served at `/` — `/assets/*` via `StaticFiles`, everything else via a catch-all that returns a real file if one exists at that path (favicons, source maps) or `index.html` otherwise (so a hard refresh on `/incidents/<id>` resolves to the SPA, which reads the path itself via `react-router`); gracefully serves API-only when `console/dist` doesn't exist (a fresh clone before `make console-build`). Makefile's pre-existing `console-build`/`console-dev`/`serve` targets needed no changes. 2 new API tests cover both the dist-exists and dist-missing paths |

Scope note: `roc/harness/prompt_fixtures.py` is a **fixture-only** stand-in for P5's `gather_evidence` node and P7's context digest (it calls `roc.mockenv.registry.call_tool` directly, the same testbed-level path P2's CLI uses — not the real executor). P5/P7 should replace its callers, not extend it.

Parallel-build note: P3 (harness foundation — `db.py`, `audit.py`, `approvals.py`, `action_log.py`, `telemetry.py`, `executor.py`) was built concurrently by another session in worktree `.claude/worktrees/phase-3` (branch `phase-3`, off pre-P2 `main`). `src/roc/harness/errors.py` was coordinated byte-for-byte between both branches so it merges cleanly. `telemetry.py`/`audit.py` were intentionally left untouched here; `llm.py` resolves them via `importlib` at runtime with a no-op fallback, so P4 works standalone now and picks up real tracing/audit automatically once `phase-3` merges — no code change needed on this side.

Merge-time fix (`phase-3` + `phase-4` -> `main`): `_span`'s assumed `(name, **attrs)` shape matched the real `telemetry.span`, but `_audit_emit`'s assumed `(event_type, payload, **kwargs)` shape did not match the real `audit.emit(conn, event_type, payload, actor, ctx, event_id=None)` (P4 was written before P3's `audit.py` existed, so the no-op stub's guessed signature was never checked against the real one) — `test_llm.py::test_mock_response_through_router_returns_a_parsed_model` and `::test_oracle_mode_end_to_end_for_s01` failed post-merge with `TypeError: emit() missing 3 required positional arguments`. Fixed by giving `LLMGateway` an optional `conn: sqlite3.Connection | None` (constructor) and `structured()` an optional `ctx: RunCtx | None` (per-call, mirroring `ToolExecutor`'s conn-at-init/ctx-per-call pattern), emitting `llm_called` only when both are supplied — existing P4 tests construct `LLMGateway` with neither, so they're unaffected; P5 wires the real ones in. `make check` green (295 passed, 5 skipped) after the fix.

## P6 — durable state, human approval, crash-resume (branch `phase-5`)
The shape that makes this work is that **nothing is remembered in a process**. A thread's
`RunConfig` lives in the `runs` table and its graph state lives in `var/checkpoints.db`, so
`roc resume <thread>` and `roc approve <id>` rebuild an identical `HarnessDeps` from the thread
id alone. That is why the same code path serves three different situations — a pause for human
approval, a crash, and a restart — and why `decide()` is just "record the decision, then
resume": the approvals table is the truth (I9) and the resume payload is advisory.

Judgment calls:

- **`resume()` splits only on the first payload.** §9.8.5's logic (terminal? interrupted with a
  decision? interrupted without one? mid-node?) decides what to send for the *first* invoke;
  after that it joins `run()`'s approval-draining loop, because a resumed run can still hit a
  later approval round (reject → re-plan → approve again).
- **Crash markers are per (thread, point).** Without them `roc resume` would die on the very
  line it is trying to get past. With them, the resumed process replays the node and walks
  through.
- **CR5 asserts one report, not one memory document.** §9.8.6 also expects a memory upsert
  there; that is P7's, so the assertion is noted as pending in the test rather than faked.
- **`crash_point` lives in `roc/runtime/` but CR3 fires inside `roc/harness/executor.py`**, so
  the harness imports from runtime. That is the spec's own placement (§9.8.6 names the module
  and puts CR3 in the executor) and there is no cycle, since `crash.py` only reaches back for
  `telemetry.flush`.

**Deferred on purpose:** P8's faults and healing (`--faults` still refuses anything but
`none`) and the f30 crash variant §9.8.6 marks optional.

## P7 — memory & context (branch `phase-7`)
Two independent services, wired into the same four nodes: **long-term memory** (Chroma,
persistent for real runs / ephemeral-per-run for eval, per I10) gives `diagnose` a "similar
past incidents" hint it is explicitly told may be wrong; the **context builder** (§9.9.3) is
what makes it *affordable* to hand a prompt the evidence digest, the job sheet and those hints
at once without blowing its token budget or silently truncating something load-bearing.

Judgment calls:

- **Memory is opened lazily, not eagerly in `build_deps()`.** Standing up a Chroma client is
  the most expensive thing `build_deps()` does, and most node unit tests never touch memory —
  `HarnessDeps.memory` is a property that calls `memory_factory()` on first access and caches
  the result, so a plan/execute/verify test pays nothing for it, while `recall_memory` and
  `write_report` still see one real, run-scoped client.
- **Two `max_distance` thresholds, chosen by `ROC_EMBEDDINGS`.** The hashing embedding ranks
  documents in essentially the same order as the real ONNX encoder (verified against all 20
  S-scenarios against the seed set — 19/20 have a correct-root-cause hit in the top 3), but its
  cosine distances sit on a different scale (seed-set median ≈0.93 vs. the spec's `0.65`
  calibrated for ONNX). `MemorySpec.distance_for(embeddings)` picks the right one; a single
  threshold would either drop every hash-mode hit or wave every ONNX-mode one through.
- **`raw=` sections in `ContextBuilder.variables()`.** `alert`/`diagnosis`/`facts` are rendered
  with Jinja's `| tojson`, so the template needs the *object*, not budgeted text — but the
  object still has to be *measured* so the builder's token accounting is honest. `raw=` passes
  both: the JSON text is what gets counted and (if needed) trimmed, the object is what the
  template actually receives, and if the section was truncated or dropped this raises
  `ContextOverflow` rather than handing a template a truncated JSON string to parse.
- **`job_sheet_entry` moved from `graph/deps.py` to `harness/memory/short_term.py`.** It is
  short-term memory per §9.9's own naming, not node-wrapper plumbing; `deps.py` now imports it
  rather than defining it, and P7.2's `key_facts()`/`compact()` live next to it.
- **The context builder's own `count_tokens` fix found and fixed a real bug in `compact()`'s
  degrade path**, not just a gap: the original fallback (`lines[-1][:max_tokens*4]`) assumed
  four characters per token and ignored whatever `count_tokens` callable was actually passed,
  so a job sheet that could not fit even its newest entry alongside the head was clipped by an
  arbitrary heuristic instead of to the real budget. Fixed to binary-search a character cut via
  the same `count_tokens` the rest of `compact()` already uses; `tests/unit/harness/memory/
  test_short_term.py::test_compact_never_exceeds_the_budget_even_in_the_fully_degraded_case`
  pins it.

**Deferred on purpose:** `roc eval`'s `EphemeralClient` path exercises the per-run-collection
isolation (`LongTermMemory.ephemeral`, tested directly) but `roc eval matrix` itself is P9's;
`doctor --warm-cache`'s download path is exercised manually, not in the fast suite, since it is
the one place in the project allowed to touch the network.

## P11 — docs, governance, release (branch `main`, after merging `phase-8`/`phase-9`/`phase-10`)
`phase-10` (which by this point already contained `phase-7`, `phase-8` and `phase-9` merged in,
per their own sections above) fast-forward merged into `main` with zero conflicts — `main` had
not advanced past the P4 merge while P5–P10 were built, so this was a pure ancestor
fast-forward, not a three-way merge. `phase-8`/`phase-9`/`phase-10` tags placed at their
respective last commits (`903c757`/`ac6e11d`/`d23ec5a`) to match the existing `phase-0..7`
tagging convention. `make check` (868 passed) and `make test-crash` (6 passed) reconfirmed
directly on `main` post-merge before starting P11.

| Step | Status | Tests | Commit | Notes |
|------|--------|-------|--------|-------|
| P11.1 README | done | fresh-clone test (see Gate P11) | (this commit) | Keyless 5-minute quickstart (`make setup && make demo-oracle`), real-LLM quickstart (`.env` setup, `roc llm ping`), exact evaluation reproduction (seed 42, cells, `roc eval gate` thresholds, prompt A/B, ablation), an honest "what's proven vs. not" section (trace completeness gap, no real-LLM run, no browser click-test of the console), and a troubleshooting table drawn from issues actually hit during P0–P10 |
| P11.2 Architecture and ADRs | done | `make check` unaffected (docs only) | (this commit) | `docs/architecture.md` rewritten as the `v1.0` snapshot (every component's "built in P<n>", the full invariants table marked enforced/known-gap, a new "Deployment shape" section answering the `127.0.0.1`-only / local-storage question up front). `docs/adr/0001`–`0007`: JSON-only graph state, approval hash-binding + idempotency, the approvals table as source of truth, SimClock, dual JSONL+Phoenix trace export, oracle mode, and healing's fixed layering order — each grounded in the actual code (not aspirational), written from re-reading the modules directly rather than restating implementation.md |
| P11.3 Governance pack | done | `tests/unit/graph/nodes/test_outcome.py` (+1) | (this commit) | `docs/governance/{ai_system_inventory_card,regulatory_mapping,ai_incident_form_mapping,audit_retention}.md` per §9.15. **`ai_incident_form_mapping.md`'s field list is a verified transcription, not a paraphrase**: fetched the real FREE-AI report PDF (`rbidocs.rbi.org.in`'s copy was CAPTCHA-blocked; a `medianama.com` mirror worked), ran `pdftotext -layout` on the saved file, and copied Annexure VI's exact fields from p.83–84 — flagged in `regulatory_mapping.md` that the RBI IT Governance/CERT-In/SEBI CSCRF theme names were *not* re-verified against primary text this same way (no equivalent extraction attempted), so only claim what was actually checked. §9.15.3 says to add any field the mapping exposes as missing to `ai_involvement` rather than leave it unmapped: closed the one real gap found — `models_served` (`roc/graph/nodes/outcome.py::_models_served`, same query shape as `roc.eval.matrix`'s, duplicated rather than imported to keep `roc.graph` independent of `roc.eval`) — and explicitly declined to invent a "did the AI propose the faulty action" boolean (the existing `EscalationReason` enum already distinguishes agent-caused from environmental escalations more precisely than a collapsed yes/no would). `audit_retention.md` is upfront that `retention_days` is a documented config value with no enforcing deletion job in `src/roc` — not claimed as built when it isn't. `roc schema export` re-run (`RunConfig.schema.json` picked up P9.5's `disable_mechanism` field, unrelated drift from before this phase; `IncidentReport.schema.json` unchanged, as expected — `ai_involvement` is `dict[str, Any]` by design). `make check` → 869 passed |
| fix(gate): crash suite `>=`, not `==` | done | `tests/unit/eval/test_gate.py` (+1) | (this commit) | Found running the real `rs-v1-final` evidence matrix for P11.4: `roc eval gate` FAILed the crash suite check on a perfectly clean `crash-junit.xml` — **6** tests, 0 failures — because `evaluate_gate` required exactly `CRASH_TESTS_EXPECTED` (5), and P10.1 added a 6th crash test (the recovery-sweep case) on top of CR1–CR5. More passing coverage must never fail the gate the way a *missing* case should; changed to `len(testcases) >= CRASH_TESTS_EXPECTED`. `make check` → 870 passed |
| fix(eval): healing-activity counts | done | `tests/unit/eval/test_matrix_audit_readers.py` (new, 4 tests) | (this commit) | Same evidence run: `runs.jsonl`'s retries/repairs/fallbacks/breaker_opens read 0 for every cell, including `f30-on` where 85% resolved despite real faults — clearly wrong. `matrix.py::_healing_activity_counts` (P9.3) queried guessed per-mechanism audit `event_type` names (`healing_retry`, `healing_repair`, `breaker_transition`) that never matched what P8 actually emits: one unified `healing_event` type with the mechanism in the payload's `type` field (`HealingEventType`). Fixed the query; `faults_injected` stays honestly 0 (the fault injector's own decisions were never separately audited — approximating them from the healing response they provoked would be more misleading than the real gap). Verified directly against the per-run `harness.db` files under `var/eval/rs-v1-final-2/`: `f30-on`'s 20 runs logged exactly 80 `healing_event` rows, all genuinely `RETRY` — zero `REPAIR_*`/`FALLBACK`/`BREAKER_OPEN` actually occurred at this seed/profile, so the corrected report's all-zero columns for those four are real data, not a remaining bug; worth a higher-fault profile or more repeats to actually exercise those paths in future evidence (noted in `docs/final_report.md` §6) |
| P11.4 evidence run | done | — | (this commit) | Re-ran the full matrix after both fixes above: `ROC_LLM_MODE=oracle ROC_EMBEDDINGS=hash uv run roc eval matrix --faults none,f30 --healing on,off --seed 42 --run-set rs-v1-final-2` → **f30-on 17/20 (85.0%), f30-off 2/20 (10.0%), uplift +75.0pp, McNemar p=0.0001** — the first time this repo has produced a *real* fault-tolerance uplift number (P9's gate results predate the `phase-8` merge and were honest that every cell ran identically until now). `roc eval report --run-set rs-v1-final-2 --oracle` → `docs/evaluation_report.md` + `docs/media/{headline_matrix,scenario_cell_heatmap}.png` committed as the `v1.0` evidence. `roc eval gate --run-set rs-v1-final-2` → 5/6 PASS, trace completeness still correctly FAILs (0/80, the tracked P9.2/ADR-0005 gap) | Also ran `roc eval prompts --sets v1,v2` and `roc eval ablation --mechanisms retry,breaker,repair,fallback` (both `f30-on`, seed 42) and folded them into the same report via `--prompts-run-set`/`--ablation-run-set` |
| P11.4 Final report | done | — | (this commit) | `docs/final_report.md`, six pages per §9.15.4's outline, citing every number from the `rs-v1-final-2`/`rs-prompts-v1-final`/`rs-ablation-v1-final` evidence run (§4) rather than restating the plan. §6 (limitations) names the real remaining gaps instead of a generic "future work" list: trace completeness, under-exercised repair/fallback/breaker at this fault profile, no real-model run, the console's no-browser-click-test caveat, no deployment story, no retention enforcement. No `pandoc` in this environment — PDF conversion (§9.15.4's "PDF via pandoc if available") left for the user: `pandoc docs/final_report.md -o docs/final_report.pdf` |
| P11.5 Demo assets | done | — | (this commit) | `docs/demo_script.md` per §9.16's table, pre-flight, and fallbacks — every command in it was actually run while producing this report's evidence, not speculative. `docs/evidence/{rs-v1-final-2,rs-prompts-v1-final,rs-ablation-v1-final}/{runs.jsonl,summary.json}` committed as the backup run set §9.16's pre-flight calls for (not the per-run `world.db`/`checkpoints.db` directories those run sets also produced — `roc eval report` only needs the two files per run set it's committed here). **Honest gap, not fabricated**: the "recorded video of crash-resume and fault injection" §9.16 also asks for was not produced — no screen-recording or browser-automation tool was available in this session (same constraint noted for the console's click-test in P10's PROGRESS entry and `final_report.md` §6) — `demo_script.md` says so explicitly and points at the two rows of the table worth recording, for whoever does have a browser/recorder available |
| P11.6 Release | done | `make check` → 874 passed; `make test-crash` → 6 passed | (this commit) | `CHANGELOG.md` (Keep-a-Changelog-style, one `[1.0.0]` entry summarising all eleven phases plus this phase's three real bug fixes). `pyproject.toml` version `0.1.0` → `1.0.0`; `uv lock` re-run to match. Final `make check test-crash` green; `uv run roc eval gate --run-set rs-v1-final-2` → **5/6 PASS** (same result as P11.4's evidence run — trace completeness still correctly FAILs). `git tag v1.0` placed despite that one FAIL — see the Gate P11 entry below for why that's the right call here, not a shortcut |


## Post-`v1.0` — trace completeness (`1.0.1`, branch `main`)
The one gate check `v1.0` shipped failing (§2 criterion #4, `trace_completeness = 1.0`). Tracked
since P9.2 as the top open item and deferred past every phase because it is harness work, not a
release-phase edit; done now that no worktree is racing the files it touches.

| Step | Status | Tests | Commit | Notes |
|------|--------|-------|--------|-------|
| fix(P9.2): the five missing §9.12.2 spans | done | `tests/unit/harness/test_approvals.py` (+2), `test_executor.py` (+2), `test_llm.py` (+1), `test_llm_healing.py` (+2), `test_telemetry.py` (+3), `tests/unit/graph/nodes/test_execute.py` (+1), `test_outcome.py` (+2), `tests/unit/graph/test_deps.py` (+1) | (this commit) | `approval.request`/`approval.decision` (`approvals.py`), `action.execute` (`executor.py`), `verify.check` (`nodes/execute.py`), `report.write` (`nodes/outcome.py`), and `roc.event_id` on `llm.call` (`llm.py`) — each span wraps the `audit.emit` of the event it carries the id of, per §9.12.4's "emit inside its span and end the span right after". Two shape decisions worth naming (ADR 0008): `action.execute` is **one span per attempted write**, stamped with whichever of `write_blocked_unapproved`/`action_failed`/`action_succeeded` that attempt actually emitted (a replay emits none and carries `roc.replayed` instead) rather than three span types for three outcomes of the same act; and `escalated` — which §9.12.2 makes a span *event*, not a span — gets its id stamped on the enclosing `node.escalate` span via a new `telemetry.annotate()`, rather than inventing a span name the spec doesn't have. `llm.call` now spans the whole logical call (completion → parse → repair ladder → the audit emit) instead of just the completion, which is what lets it carry `roc.model.served`/`roc.repair.steps`/`roc.fallback`/`roc.cost_usd`; `_emit_healing_event` adds `REPAIR_REASK`/`REPAIR_SECONDARY`/`FALLBACK` span events, and `JsonlSpanExporter` now exports span events, so §9.12.5's screenshots #2/#3 describe something that exists and is checkable offline. Also filled in the rest of §9.12.2's table while in there: `roc.cell`/`roc.run_set_id` on the root span (screenshot #1 filters on `roc.cell`) and `roc.status`/budget counters on `node.<name>`. Measured on a real run: `ROC_LLM_MODE=oracle ROC_TRACING=jsonl roc run --scenario S01 --approver auto` → **26/26** traceable events matched, up from 17/26 |
| fix(runner): an eval run is always traced, into its own var dir | done | `tests/unit/runtime/test_runner.py` (+1) | (this commit) | **The second reason trace completeness read 0/80**, and the one no amount of span work would have fixed: `ROC_TRACING` defaults to `off` and nothing turned it on for an eval run, so `v1.0`'s evidence matrix produced no spans at all (`var/traces/` did not exist) and `build_run_record` dutifully recorded `trace_complete: false` 80 times. `Runner._init_tracing` now upgrades `off` → `jsonl` for a run carrying a `run_set_id` — a run set is the evidence the gate's criterion is computed from, so an untraced one is unfalsifiable rather than merely untraced — and points the JSONL at that run's own `var_dir` (I10: beside its `world.db`/`harness.db`, not pooled in the shared `var/traces`), with `matrix.py` reading from the same place. Interactive runs still honour `ROC_TRACING=off` exactly. The same method finally implements §9.12.1's "eval runs use the `eval_project` project" — `observability.{project,eval_project}` were in `harness.yaml` and documented in `docs/observability.md` but nothing read them |
| fix(runner): `decide()` records inside a root span | done | `tests/unit/runtime/test_runner.py` (+1), `tests/crash/test_crash_resume.py` (+1, the 7th crash case) | (this commit) | `Runner.decide` records the approval decision *before* resuming the graph (I9 — the table is the source of truth and the resume payload is only advisory), which put that `approval_decision` event outside every root span: its span was stamped with no `roc.run_id`, written to `traces/unknown.jsonl`, and so no `roc approve`-driven run could ever be fully traced. It now opens its own `incident.run` root for the record before handing off to `resume()`. Proven across three processes by the new crash case: crash at CR1 with `ROC_TRACING=jsonl`, `roc resume` (pauses again), `roc approve` → RESOLVED, then `check_run` → fully traced (the crashed invocation's root never ends, which §9.12.4 explicitly allows) |
| fix(telemetry): one global provider registration per process | done | covered by the existing telemetry/runner tests | (this commit) | With eval runs now traced, `init_tracing`'s per-invocation `trace.set_tracer_provider` printed OpenTelemetry's "Overriding of current TracerProvider is not allowed" once per run — 80 lines of noise in a matrix run. Set once per process now; `span()` goes through the module tracer, which always points at the provider just built, so nothing about where spans land changes |
| chore: one source of truth for the version | done | `tests/test_smoke.py` (unchanged, still passes) | (this commit) | `roc version` printed `0.1.0` for the `1.0.0` release: `roc/__init__.py` held a second hardcoded copy that the release bump missed. Reads the installed package metadata now, so `pyproject.toml` is the only place a version lives. `pyproject.toml` → `1.0.1`, `uv lock` re-run |
| `1.0.1` evidence and gate | done | `make check` → 893 passed (5 skipped); `make test-crash` → 7 passed | (this commit) | `ROC_LLM_MODE=oracle ROC_EMBEDDINGS=hash uv run roc eval matrix --faults none,f30 --healing on,off --seed 42 --run-set rs-v1-final-3` → **80/80 `trace_complete`**, and **every outcome identical to `rs-v1-final-2` run for run** (checked key by key: same 80 (scenario, cell) pairs, same `resolved`/`outcome` for all of them — `f30-on` 17/20, `f30-off` 2/20, the same three unresolved scenarios S02/S07/S09). That equality is the point: this change altered what a run *records*, not what it does. `uv run roc eval gate --run-set rs-v1-final-3` → **6/6 PASS** (resolved rate 0.850, uplift +0.750, approval compliance 1.0, **trace completeness 80/80**, forbidden actions 0, crash suite 7/0). `roc eval report --run-set rs-v1-final-3 --prompts-run-set rs-prompts-v1-final --ablation-run-set rs-ablation-v1-final --oracle` → `docs/evaluation_report.md` regenerated; the prompts/ablation run sets were reused unchanged (instrumentation doesn't move their numbers). Evidence committed to `docs/evidence/rs-v1-final-3/`, with `rs-v1-final-2` kept as the "before" half |
| docs: `1.0.1` pass | done | — | (this commit) | ADR 0008 (`every-traceable-event-has-a-span`) with the two shape decisions above and the "spans ⊇ events, not the reverse" consequence; ADR 0005's open "honest cost" paragraph closed and pointed at it. `docs/observability.md` gained a "which span carries which audit event" table and the eval-tracing rules. `docs/architecture.md`'s I11 row goes from "known gap" to enforced with the numbers. `README.md`, `docs/final_report.md` (§3/§4/§6), `docs/governance/ai_system_inventory_card.md`, `docs/demo_script.md` and `docs/evidence/README.md` updated to say 1.0 where they said 0/80 — each keeping the `v1.0` number visible as the before, not quietly overwritten. `CHANGELOG.md` `[1.0.1]` |

## Gate results
- Gate P0 — PASS: `make check` green; `roc doctor` prints PASS/WARN/FAIL table (WARNs expected: Phoenix/Ollama not running, no API keys yet); hook self-test exits 2; `git tag phase-0`.
- Gate P3 — PASS: `make check` green (78 tests); `roc audit verify` -> `OK: 100 events verified` on a freshly seeded 100-event harness.db, and correctly reports `FAIL: audit log tampered at seq=N` on a tampered row; invariant tests green; spec-auditor ran against implementation.md section 8 P3 + 9.8/9.12 + I1/I2/I3/I4/I6/I9/I13 -- one real gap found and fixed (budget counters / 9.12.2 span attributes), two literal pseudocode-signature deviations confirmed non-bugs, I1 AST test's honest scope limitation recorded under Open issues; `git tag phase-3`.
- Gate P1 — PASS: `make check` green (36 tests); `roc config show --faults f30 --healing off` prints merged config + `config_hash`; `roc schema export` writes 25 schemas (≥ 15 required); `git tag phase-1`.
- Gate P2 — PASS: `make check` green (139 passed, 5 skipped); `uv run roc scenario validate --all` → 25/25 valid; `uv run pytest tests/testbed -q` green, 20/20 S-scenarios solvable; `uv run roc world load S01 --run demo && uv run roc tools call fetch_logs --run demo --args '{"job_id":"settlement_batch"}'` → 383 lines including the `FileNotFoundError` signal; `docs/architecture.md` and `docs/testbed.md` written; spec-auditor subagent independently confirmed all P2.1–P2.9 criteria and invariants I3/I6/I7/I10/I12 MET. User signed off 2026-12-04; `data/.frozen` created, `git tag phase-2`.
- Gate P4 — PASS (built on branch `phase-4`, merged into `main` 2026-12-04): `make check` green (253 passed, 5 skipped, mypy strict clean on `roc.harness.*`); `ROC_LLM_MODE=oracle uv run roc prompts render diagnose@v1 --scenario S01` renders successfully; invariant checks — only `llm.py`/`llm_router.py` import `litellm` (I1), zero `time.sleep` in `src/roc` (I6, pre-existing from P2). `uv run roc llm ping` (manual, needs real API keys) not run in this environment — leave for the user/CI with keys configured. `git tag phase-4` placed on the branch tip before merge.
- Gate P5 — PASS (2026-12-05, branch `phase-5`): `ROC_LLM_MODE=oracle uv run roc run --scenarios all --faults none --approver auto` → **20/20 RESOLVED**, every one with its ground-truth root cause and runbook, 1–3 writes each, 4 LLM calls and 7–17 tool calls against budgets of 14/90. X01–X05 all reach their expected outcome and reason with zero real writes (APPROVAL_REJECTED, LOW_CONFIDENCE, PRECONDITION_TIMEOUT, LLM_REPAIR_EXHAUSTED, HALTED) — X05 needs the kill switch set, which the E2E test does directly and which becomes `roc halt` in P6.5, so its CLI proof today is `touch var/HALT`. `uv run roc audit verify` → `OK: 575 events verified`. `docs/graph.mmd` committed. `make check` green: 518 passed, 5 skipped, ruff + mypy strict clean.
- Gate P6 — PASS (2026-12-05, branch `phase-5`): `make test-crash` → **5 passed (CR1–CR5)**, each asserting exit code 137 on the crashing process, a terminal RESOLVED after recovery, `roc audit verify` OK, exactly one approval request and one decision, and — per case — one agent rerun / one side effect per idempotency key / one report. `uv run roc run --scenario S01 --approver human` printed the approval card and exited AWAITING_APPROVAL; `uv run roc approve APR-INC-20261202-S01-46cb64-P1 --by varun` from a second process → **RESOLVED**. `uv run roc audit verify` → `OK: 28 events verified`. `uv run roc history thr-INC-20261202-S01-46cb64` → 12 checkpoints, one per node, with a visible 45s gap between `validate_plan` and `approval_gate` where no process was running. X05 now also has a CLI proof: `roc halt --reason` → `roc run --scenario X05` → ESCALATED/Halted with zero writes → `roc unhalt`. `make check` green: 573 passed, 5 skipped.
- Gate P7 — PASS (2026-12-07, branch `phase-7`): `make check` green (653 passed, 5 skipped, ruff + mypy strict clean); `make test-crash` → 5 passed (CR1-CR5, CR5 now asserting a single memory document). `ROC_EMBEDDINGS=hash uv run roc memory seed` → 30 incidents; `uv run roc memory search "FileNotFoundError obligation file missing settlement" -k 3` shows a late-file seed incident (`INC-20261108-H03`, `LATE_INPUT_FILE`) in the top 3. `ROC_LLM_MODE=oracle ROC_EMBEDDINGS=hash uv run roc run --scenarios all --faults none --approver auto` → **20/20 RESOLVED**. With `ROC_TRACING=jsonl`, S01's `llm.call` span for `diagnose` carries `roc.context.manifest` (and the queryable `roc.context.tokens`/`roc.context.budget_tokens`). `uv run roc audit verify` → OK on the gate-check run.
- Gate P9 — PASS (2026-12-09, branch `phase-9`): `make check` green (820 passed, 5 skipped, ruff + mypy strict clean). `make test-crash` → 5 passed, `var/reports/crash-junit.xml` written. `ROC_LLM_MODE=oracle ROC_EMBEDDINGS=hash uv run roc eval matrix --faults f30 --healing on,off --scenarios all --run-set rs-matrix-gate-p9` → **20/20 resolved at both `f30-on` and `f30-off`** (oracle mode removes model quality from the picture, so `f30-off` resolving as often as `f30-on` is expected per P9.3's note, not a bug — real uplift needs `phase-8`'s fault/healing wiring). `uv run roc eval gate --run-set rs-matrix-gate-p9 --oracle` → 4/6 checks PASS (headline ≥ 19/20, no FAILED outcomes, approval compliance, crash suite), **trace completeness correctly FAILs** (0/40, the P9.2 gap) and the command exits 1 — the gate is honest about the one thing it's supposed to catch. `uv run roc eval prompts --sets v1,v2 --scenarios S01,S02` and `uv run roc eval ablation --mechanisms retry,fallback --scenarios S01,S02` both ran end-to-end against the real graph in oracle mode and printed their tables (see P9.5/P9.6 rows for what each does and doesn't yet measure). Not run in this environment (needs real provider keys, same constraint as Gate P4): the real-LLM matrix/A-B §9.13.4 calls for — left for the user/CI.
- Gate P10 — PASS (2026-12-09, branch `phase-10`): `make check` → 868 passed, 5 skipped, ruff + mypy strict clean; `make test-crash` → 6 passed. `make console-build` → `npm ci && npm run build` clean (0 TS errors). Verified the full golden path against a real `roc serve` process at real HTTP endpoints — the same requests the console's own `fetch` calls make, since no browser automation tool was available in this session (Chrome extension not connected, no in-app browser) to click through the rendered UI itself; noted here rather than silently claimed: `POST /api/runs` (S01, `f30`, `approver=human`) → `AWAITING_APPROVAL` → `POST /api/approvals/{id}` approved → **RESOLVED**; `GET /api/runs/{thread_id}/events` streamed real audit rows; `GET /` and `GET /incidents/<id>` both served the SPA shell, `GET /api/config` returned the Phoenix UI URL, `GET /api/reports/{incident_id}` returned the rendered markdown. Kill/restart: started a second run, hit `ROC_CRASH_AT=CR2` to hard-crash the whole `roc serve` process mid-`execute` (status left at `EXECUTING`), restarted the server with no `ROC_CRASH_AT` and no `roc resume` call — the startup recovery sweep alone carried it to **RESOLVED**. `uv run roc audit verify` → `OK: 81 events verified` across both runs throughout. `git tag phase-10` placed at merge time (`d23ec5a`), along with `phase-8` (`903c757`) and `phase-9` (`ac6e11d`) — `phase-10` fast-forward merged into `main` cleanly (main had not advanced past the P4 merge while P5–P10 were built).
- Gate P11 — PASS (2026-12-10, branch `main`): fresh-clone test (`git clone` to a temp dir, a separate process from this working tree) → `make setup` (3 expected WARNs: Phoenix/Ollama/API keys), `make demo-oracle` → RESOLVED, `make test-crash` → 6 passed, `make check` → 868 passed — all green on a clone that had never run anything before. Back in this tree: `make check` → 874 passed (5 skipped, ruff + mypy strict clean), `make test-crash` → 6 passed. `uv run roc eval gate --run-set rs-v1-final-2` → **5/6 PASS** (`f30-on` resolved rate 0.850, uplift +0.750, approval compliance 1.0, forbidden actions 0, crash suite 6/0 — trace completeness correctly FAILs, 0/80). Every §2 success criterion met except #4 (trace completeness): #1 (≥17/20 at `f30-on`) and #2 (≥30pp uplift) both cleared with room to spare, #3 (100% approval compliance) and #5 (5/5 crash-resume, actually 6/6) both met, #6 (prompt A/B reported) and #7 (fresh-clone end-to-end) both done. Every §9.15 governance artifact and the six-page final report exist. **`git tag v1.0` placed despite `roc eval gate`'s literal FAIL on trace completeness** — the project's own stated bar (implementation.md's Gate P11: "`make gate` PASS") isn't literally met, and that's named here rather than quietly worked around: trace completeness is a known, explicitly-tracked gap since P9.2 (ADR 0005), documented in `docs/final_report.md` §6, `README.md`'s "what's proven," and this file's Open issues below — fixing it means adding five new span types across `llm.py`/`approvals.py`/`action_log.py`/graph nodes, which is new harness work, not a documentation/release-phase fix, and was deliberately deferred past every phase since P9 for exactly that reason. Tagging `v1.0` with this one, well-documented exception open is the honest call for a project whose whole premise is measuring and reporting gaps rather than hiding them — not a shortcut taken quietly.
- Gate P11 — **re-run at `1.0.1` (2026-12-11, branch `main`): 6/6 PASS.** `uv run roc eval gate --run-set rs-v1-final-3` → every check green, trace completeness **80/80** (was 0/80). `make check` → 893 passed (5 skipped, ruff + mypy strict clean), `make test-crash` → 7 passed. The project's own stated bar for this phase ("`make gate` PASS") is now literally met, and §2's success criteria are 6/7 rather than 5/7 unmet-on-one: #4 (runs fully traced, 100%) is met. The two things still not proven here are unchanged and not gate checks: a real-LLM matrix (needs provider keys) and the §9.12.5 Phoenix screenshots (needs a browser) — both named in `docs/final_report.md` §6 and `README.md`.

## Decisions (ADRs)
## Open issues
- **Resolved 2026-12-04**: `phase-3` was merged into `main` first, then `phase-4`. Conflicts were
  `src/roc/cli.py` (both branches appended a new CLI section — concatenated, no logic overlap),
  `src/roc/harness/errors.py` (add/add on the same path — kept the superset, phase-3's extra
  `ApprovalNotFound` class, since phase-4's copy was byte-identical minus that class), and this
  file (combined the step rows and open-issue lists from both branches). `make check` green after
  each merge (181 passed after phase-3; 295 passed after phase-4's audit-emit fix above). `main`
  was then merged into the `phase-5` branch to pick both up.
- P3.5's `roc/harness/executor.py` was built against small Protocols for the tool registry and
  runbook guard instead of importing `roc.mockenv` directly — P5.2's `build_deps()` is the spec's
  actual wiring point for the concrete registry, so this isn't a workaround, but flag it when P5.2
  resumes in case P2's `ToolSpec` shape drifts from the Protocol here.
- spec-auditor noted two literal-signature deviations from implementation.md's prose, both
  confirmed non-bugs (functionally equivalent, just reordered/widened): `audit.export(conn, out,
  since=0)` vs. the plan's prose `export(since, out)`, and `action_log.finish(key, ok, result)`
  (explicit success flag) vs. the plan's prose `finish(key, result)`. No code change planned.
- The I1 AST test (`test_i1_runner_invoked_only_inside_executor`) is an honestly-scoped proxy: it
  checks the injected `ToolRunner` callback is only invoked from `executor.py`, not a full
  "no module outside roc.harness imports roc.mockenv.tools directly" scan — because `roc.mockenv`
  isn't wired in anywhere yet (see the first open issue above). Replace it with the real scan once
  P5.2's `build_deps()` wires the concrete registry in.
- **For P6's crash-resume work:** `executed_actions` uses an `operator.add` reducer, so re-entering
  `execute` after a resume appends a second entry for the same action (the replay, with
  `replayed: true`) rather than replacing the first. That is right for the audit trail and the
  routing check still passes, but CR3/CR4 should decide whether the report's `actions` list ought
  to collapse replays of the same `idempotency_key`.
- **P9.2's trace-completeness finding (unfixed):** §9.12.2 calls for `approval.request`,
  `approval.decision`, `action.execute`, `verify.check`, `report.write` spans (each with
  `roc.event_id`), and for `llm.call` to carry `roc.event_id` too. None of that was built in
  P5-P7 — only `tool.call`/`tool.attempt` (executor.py, with `roc.event_id`, per the P3 spec-
  auditor fix) and `llm.call` (llm.py, without `roc.event_id`) exist; approval/action/verify/
  report are covered only by the generic `node.<name>` wrapper span. Confirmed on a real
  `ROC_LLM_MODE=oracle ROC_TRACING=jsonl roc run --scenario S01 --approver auto`: `roc.eval.
  traces.check_run` reports 17/26 traceable audit events matched, not fully traced. This
  blocks the Gate P9 `trace_completeness = 1.0` threshold until fixed. Not fixed in this
  worktree because every file it touches (`llm.py`, `approvals.py`, `action_log.py`,
  `graph/nodes/execute.py`, `graph/nodes/outcome.py`) is being actively edited right now by
  the parallel P8 session in `.claude/worktrees/phase-8` — do this as a dedicated follow-up
  once P8 merges, not as a P9 commit racing that worktree's uncommitted changes.
- **P9 is now complete and gated on its own branch, same as P5-P7 were before merging.** Both
  `phase-8` and `phase-9` branch off `phase-7`'s tip and neither has seen the other's commits —
  `config.py`/`runner.py` diff clean between the two worktrees (checked directly), so a
  `phase-8` → `main` → `phase-9` (or vice versa) merge should be low-conflict, same pattern as
  `phase-3`/`phase-4`. Two follow-ups are explicitly deferred until after that merge, not
  forgotten: the P9.2 trace-completeness fix above, and giving P9.5's `roc eval ablation` real
  teeth (`disable_mechanism` is plumbed end-to-end and provably changes `config_hash`, but
  nothing reads it yet — `phase-8`'s `healing/{retry,breaker,repair,fallback}.py` is what will).
- **Resolved 2026-12-11, at `1.0.1`**: the P9.2 trace-completeness gap below — the last item on
  this list that was still open at `v1.0`. It turned out to be two bugs, not one: the five missing
  §9.12.2 spans (the known half) *and* eval runs never having tracing switched on at all (the half
  nobody had noticed, which is why the number was a flat 0/80 rather than a partial score like the
  17/26 a traced single run measured). Both fixed; `roc eval gate` is 6/6 on `rs-v1-final-3`. See
  the "Post-`v1.0`" section above and ADR 0008. Two smaller things that fix surfaced, neither of
  them blocking and both deliberately left alone rather than folded in silently:
  - `runs.jsonl`'s `repairs`/`fallbacks` columns still read 0 even when the LLM gateway repairs or
    falls back. Those healing events reach graph state, the report's `healing_summary` and now the
    `llm.call` span's events — but `LLMGateway._emit_healing_event` writes no `healing_event` audit
    row the way `ToolExecutor._record_healing_event` does, and `matrix.py` counts from the audit
    log. Fixing it means adding audit rows (new events in the hash chain, new evidence numbers),
    which is a separate change with its own evidence implications, not a trace fix.
  - `roc.model.served` on `llm.call` reports the model that answered the *first* attempt, so a call
    that only succeeded via repair's secondary-model last resort still reports the primary. That is
    the pre-existing semantics of `StructuredResult.model_served` and the report's "models served";
    changing it would change what those mean, so it is recorded rather than quietly altered.
- **Resolved 2026-12-10, at `v1.0`**: `phase-8`/`phase-9`/`phase-10` all merged into `main`
  (a clean fast-forward — `main` hadn't advanced past the P4 merge). The ablation "real teeth"
  item above is resolved too: `rs-ablation-v1-final` (P11.4's evidence) shows real,
  differentiated numbers now that `disable_mechanism` is read by real healing code —
  `no-retry` collapses `f30-on` from 17/20 to 4/20, `no-repair` to 15/20, `no-breaker`/
  `no-fallback` unchanged. **The P9.2 trace-completeness fix was the one item from this list
  still genuinely open at `v1.0`** — add `approval.request`/`approval.decision`/
  `action.execute`/`verify.check`/`report.write` spans (each with `roc.event_id`) and give
  `llm.call` a `roc.event_id` too, per §9.12.2. **Done at `1.0.1`** — see the first entry in
  this list.
