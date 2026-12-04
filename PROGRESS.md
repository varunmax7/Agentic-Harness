# PROGRESS — Resilient Ops Copilot
Current phase: P5 (branch `phase-5`) · Last gate passed: P4 · Next step: P5.3 (intake/gather_evidence/recall_memory/diagnose nodes)

> P3 and P4 were each built on their own branch in an isolated worktree (`.claude/worktrees/phase-3`
> off 92adf60, `.claude/worktrees/phase-4` off ed8dab5) in parallel with each other; `phase-3` was
> merged into `main` first, then `phase-4`. See "Open issues" below for how the overlap
> (`src/roc/harness/errors.py`, `src/roc/cli.py`, this file) was reconciled.

## P5 (branch `phase-5`)
P5 depends on `roc.harness.{executor,approvals,audit,telemetry}` (P3) and `roc.harness.{llm,prompts}`
(P4) via `HarnessDeps` — neither had landed on `main` when this branch started (phase-3 had only
P3.1–P3.2; phase-4 was unstarted). Per implementation.md §7 ("P3 must land before P4–P7 start in
parallel") and the `/phase` skill's own gate check, building P5.2–P5.4 (deps, node wrapper, nodes)
then would have been against stubs and likely needed rework once the real modules landed. Built only
the dependency-free slice first — P5.1 (state/status machine) and the pure half of P5.5
(`routing.py`) — and stopped there; spec-auditor confirmed that slice clean against
§9.7.1/§9.7.2/§9.7.4 and I5/I14 (2026-12-04): every field, transition and routing edge matches the
spec, no correctness findings. Now that P3 and P4 are merged into `main`, this branch merged
`main` in to pick them up and completed **P5.2** — `roc/graph/deps.py`: `HarnessDeps` +
`build_deps(run_cfg)` (opens `harness.db`, creates/opens this run's `world.db`, wires the guarded
`ToolExecutor` against the concrete `roc.mockenv` registry via three small adapters —
`_MockToolRegistry`, `_make_tool_runner`, `_RunbookGuard` — satisfying P3's `ToolRegistryProtocol`
/ `ToolRunner` / `RunbookGuard` Protocols), a `Budget` pre-flight checker (`run.budgets` from
`harness.yaml`; `max_wall_s` reads the wall clock directly — a cutoff check, not a sleep/back-off,
so it doesn't conflict with I6), and `make_node(deps)` — the §9.7.3 node-wrapper factory (span,
status-transition check, budget check, `HarnessError` → `last_error`, job-sheet entry; lets
`GraphInterrupt` propagate since it never subclasses `HarnessError`). Also reconciled
`InvalidTransition` (`roc/graph/state.py`) into the now-landed `HarnessError` hierarchy, and added
`BudgetExceeded`/`RunbookViolation` plus `HarnessError.to_state()` to `roc/harness/errors.py`.
17 tests (`tests/unit/graph/test_deps.py`): a real `build_deps()` against scenario S01 wires a
working executor (read call round-trips through the real mockenv world); `Budget` over each of
its three limits; the node wrapper's status/budget/error/interrupt-propagation paths; the
`RunbookGuard` adapter against RB-01 (unknown tool, satisfied constraint, violated constraint).
`make check` green (388 passed, 5 skipped); I1/I6 AST invariant tests unaffected (deps.py reaches
the mock world only through `roc.mockenv.registry`'s public `call_tool`/`get_spec`, never
`roc.mockenv.tools` directly).

**Note on mid-edit import drops:** while writing `deps.py` and its tests, the `format-python.sh`
PostToolUse hook ran `ruff check --fix` between consecutive `Edit` calls and twice stripped an
import as "unused" because the edit that used it hadn't landed yet (added import in one `Edit`,
usage in the next). Fixed by re-adding the import once the usage already existed in the file.
No functional impact — just notes the hook's autofix runs per-edit, not per-turn.

**Open follow-ups for P5.3+:** `deps.memory`/`deps.context` are `None` placeholders until P7
lands (per P5.3's node contract: `recall_memory` returns `[]` until then). `deps.prompts` exposes
the `roc.harness.prompts` module directly — revisit if a narrower interface turns out to be
cleaner once the nodes that read it (`write_report`'s `prompt_versions`) are built.

spec-auditor audited P5.2 (2026-12-04) against §9.7.3 and I1/I4/I5/I6/I13: node wrapper, `Budget`,
`HarnessDeps`/`build_deps`, and the Protocol adapters all MET, including the genuinely
end-to-end `test_build_deps_wires_a_working_executor`. One real finding, fixed: `_RunbookGuard`
used `resolve_path` (meant for `state`, treats a missing key as a legitimate `None` value) instead
of `match_plan`'s present/absent check for a constrained-but-omitted arg key — added a local
`_resolve_present` helper mirroring `roc.knowledge.runbooks._get_nested`'s semantics (that helper
is module-private, so copied rather than imported across the layer) and a regression test
(`test_runbook_guard_rejects_a_step_missing_a_constrained_arg`). The auditor's suggestion to drop
the `# type: ignore[return-value]` on `_MockToolRegistry.get()` was tried and reverted — mypy
fails without it (`ToolSpec` vs `ToolSpecProtocol` return-type variance); kept. `make check` green
(389 passed, 5 skipped) after the fix.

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

Scope note: `roc/harness/prompt_fixtures.py` is a **fixture-only** stand-in for P5's `gather_evidence` node and P7's context digest (it calls `roc.mockenv.registry.call_tool` directly, the same testbed-level path P2's CLI uses — not the real executor). P5/P7 should replace its callers, not extend it.

Parallel-build note: P3 (harness foundation — `db.py`, `audit.py`, `approvals.py`, `action_log.py`, `telemetry.py`, `executor.py`) was built concurrently by another session in worktree `.claude/worktrees/phase-3` (branch `phase-3`, off pre-P2 `main`). `src/roc/harness/errors.py` was coordinated byte-for-byte between both branches so it merges cleanly. `telemetry.py`/`audit.py` were intentionally left untouched here; `llm.py` resolves them via `importlib` at runtime with a no-op fallback, so P4 works standalone now and picks up real tracing/audit automatically once `phase-3` merges — no code change needed on this side.

Merge-time fix (`phase-3` + `phase-4` -> `main`): `_span`'s assumed `(name, **attrs)` shape matched the real `telemetry.span`, but `_audit_emit`'s assumed `(event_type, payload, **kwargs)` shape did not match the real `audit.emit(conn, event_type, payload, actor, ctx, event_id=None)` (P4 was written before P3's `audit.py` existed, so the no-op stub's guessed signature was never checked against the real one) — `test_llm.py::test_mock_response_through_router_returns_a_parsed_model` and `::test_oracle_mode_end_to_end_for_s01` failed post-merge with `TypeError: emit() missing 3 required positional arguments`. Fixed by giving `LLMGateway` an optional `conn: sqlite3.Connection | None` (constructor) and `structured()` an optional `ctx: RunCtx | None` (per-call, mirroring `ToolExecutor`'s conn-at-init/ctx-per-call pattern), emitting `llm_called` only when both are supplied — existing P4 tests construct `LLMGateway` with neither, so they're unaffected; P5 wires the real ones in. `make check` green (295 passed, 5 skipped) after the fix.

## Gate results
- Gate P0 — PASS: `make check` green; `roc doctor` prints PASS/WARN/FAIL table (WARNs expected: Phoenix/Ollama not running, no API keys yet); hook self-test exits 2; `git tag phase-0`.
- Gate P3 — PASS: `make check` green (78 tests); `roc audit verify` -> `OK: 100 events verified` on a freshly seeded 100-event harness.db, and correctly reports `FAIL: audit log tampered at seq=N` on a tampered row; invariant tests green; spec-auditor ran against implementation.md section 8 P3 + 9.8/9.12 + I1/I2/I3/I4/I6/I9/I13 -- one real gap found and fixed (budget counters / 9.12.2 span attributes), two literal pseudocode-signature deviations confirmed non-bugs, I1 AST test's honest scope limitation recorded under Open issues; `git tag phase-3`.
- Gate P1 — PASS: `make check` green (36 tests); `roc config show --faults f30 --healing off` prints merged config + `config_hash`; `roc schema export` writes 25 schemas (≥ 15 required); `git tag phase-1`.
- Gate P2 — PASS: `make check` green (139 passed, 5 skipped); `uv run roc scenario validate --all` → 25/25 valid; `uv run pytest tests/testbed -q` green, 20/20 S-scenarios solvable; `uv run roc world load S01 --run demo && uv run roc tools call fetch_logs --run demo --args '{"job_id":"settlement_batch"}'` → 383 lines including the `FileNotFoundError` signal; `docs/architecture.md` and `docs/testbed.md` written; spec-auditor subagent independently confirmed all P2.1–P2.9 criteria and invariants I3/I6/I7/I10/I12 MET. User signed off 2026-12-04; `data/.frozen` created, `git tag phase-2`.
- Gate P4 — PASS (built on branch `phase-4`, merged into `main` 2026-12-04): `make check` green (253 passed, 5 skipped, mypy strict clean on `roc.harness.*`); `ROC_LLM_MODE=oracle uv run roc prompts render diagnose@v1 --scenario S01` renders successfully; invariant checks — only `llm.py`/`llm_router.py` import `litellm` (I1), zero `time.sleep` in `src/roc` (I6, pre-existing from P2). `uv run roc llm ping` (manual, needs real API keys) not run in this environment — leave for the user/CI with keys configured. `git tag phase-4` placed on the branch tip before merge.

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
