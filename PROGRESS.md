# PROGRESS — Resilient Ops Copilot
Current phase: P4, built on branch `phase-4` (worktree `.claude/worktrees/phase-4`, off main post-P2) while P3 builds in parallel on branch `phase-3` (another session's worktree, off pre-P2 main) · Last gate passed: P2 · Next: merge phase-3 + phase-4 into main, then P5.1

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
| P4.1 Prompt registry | done | `tests/unit/harness/test_prompts.py` | (this commit) | `roc/harness/prompts.py`: loads/validates `prompts/<id>/<ver>.yaml`, Jinja2 `StrictUndefined` render, auto-injected `output_schema_json`, `prompt_hash` |
| P4.2 v1 prompts | done | `tests/unit/harness/test_prompts.py` (80 render cases: 4 prompts × 20 S-scenarios) | (this commit) | `prompts/{triage,diagnose,plan,report}/v1.yaml` |
| P4.3 Router factory | done | `tests/unit/harness/test_llm_router.py` | (this commit) | `roc/harness/llm_router.py`: live (real `models.yaml` roles) vs oracle/mock (dummy `openai/oracle-*` deployments); healing on/off fallback config |
| P4.4 Gateway | done | `tests/unit/harness/test_llm.py` | (this commit) | `roc/harness/llm.py`: `LLMGateway.structured()`, strict `json.loads` + Pydantic validation (no repair — that's P8/P9); `roc/harness/oracle.py` (§9.10.5); soft-imports `roc.harness.telemetry`/`audit` via `importlib` (no-op until P3 lands) |
| P4.5 Tests | done | `make check` → 253 passed, 5 skipped | (this commit) | every v1 prompt renders for all 20 S-scenarios; oracle outputs validate for every prompt × scenario pair; mock-queue round trip; healing-off router has no fallbacks |

Scope note: `roc/harness/prompt_fixtures.py` is a **fixture-only** stand-in for P5's `gather_evidence` node and P7's context digest (it calls `roc.mockenv.registry.call_tool` directly, the same testbed-level path P2's CLI uses — not the real executor). P5/P7 should replace its callers, not extend it.

Parallel-build note: P3 (harness foundation — `db.py`, `audit.py`, `approvals.py`, `action_log.py`, `telemetry.py`, `executor.py`) was built concurrently by another session in worktree `.claude/worktrees/phase-3` (branch `phase-3`, off pre-P2 `main`). `src/roc/harness/errors.py` was coordinated byte-for-byte between both branches so it merges cleanly. `telemetry.py`/`audit.py` were intentionally left untouched here; `llm.py` resolves them via `importlib` at runtime with a no-op fallback, so P4 works standalone now and picks up real tracing/audit automatically once `phase-3` merges — no code change needed on this side.

## Gate results
- Gate P0 — PASS: `make check` green; `roc doctor` prints PASS/WARN/FAIL table (WARNs expected: Phoenix/Ollama not running, no API keys yet); hook self-test exits 2; `git tag phase-0`.
- Gate P1 — PASS: `make check` green (36 tests); `roc config show --faults f30 --healing off` prints merged config + `config_hash`; `roc schema export` writes 25 schemas (≥ 15 required); `git tag phase-1`.
- Gate P2 — PASS: `make check` green (139 passed, 5 skipped); `uv run roc scenario validate --all` → 25/25 valid; `uv run pytest tests/testbed -q` green, 20/20 S-scenarios solvable; `uv run roc world load S01 --run demo && uv run roc tools call fetch_logs --run demo --args '{"job_id":"settlement_batch"}'` → 383 lines including the `FileNotFoundError` signal; `docs/architecture.md` and `docs/testbed.md` written; spec-auditor subagent independently confirmed all P2.1–P2.9 criteria and invariants I3/I6/I7/I10/I12 MET. User signed off 2026-12-04; `data/.frozen` created, `git tag phase-2`.
- Gate P4 — PASS (built on branch `phase-4`, not yet merged to `main`): `make check` green (253 passed, 5 skipped, mypy strict clean on `roc.harness.*`); `ROC_LLM_MODE=oracle uv run roc prompts render diagnose@v1 --scenario S01` renders successfully; invariant checks — only `llm.py`/`llm_router.py` import `litellm` (I1), zero `time.sleep` in `src/roc` (I6, pre-existing from P2). `uv run roc llm ping` (manual, needs real API keys) not run in this environment — leave for the user/CI with keys configured. `git tag phase-4` withheld until this branch merges with `phase-3` into `main`.

## Decisions (ADRs)
## Open issues
