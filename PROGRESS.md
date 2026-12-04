# PROGRESS — Resilient Ops Copilot
Current phase: P4 (P3 in parallel on branch `phase-3`; P5 in parallel on branch `phase-5`, other sessions) · Last gate passed: P2 · Next step: P4.1

## P5 (branch `phase-5`, parallel session)
P5 depends on `roc.harness.{executor,approvals,audit,telemetry}` (P3) and `roc.harness.{llm,prompts}`
(P4) via `HarnessDeps` — neither had landed on `main` when this branch started (phase-3 had only
P3.1–P3.2; phase-4 was unstarted). Per implementation.md §7 ("P3 must land before P4–P7 start in
parallel") and the `/phase` skill's own gate check, building P5.2–P5.4 (deps, node wrapper, nodes)
now would be against stubs and likely need rework once the real modules land. Built only the
dependency-free slice — P5.1 (state/status machine) and the pure half of P5.5 (`routing.py`) — and
stopped there. **Open follow-up for whoever resumes P5:** `InvalidTransition` in `roc/graph/state.py`
is a local exception, not a `HarnessError` subclass, because `roc.harness.errors` doesn't exist on
this branch yet; reconcile it (and build `roc/graph/deps.py`, `nodes/*.py`, `build.py`, P5.6 runner)
once P3 and P4 gate. spec-auditor confirmed P5.1/P5.5 clean against §9.7.1/§9.7.2/§9.7.4 and I5/I14
(2026-12-04): every field, transition and routing edge matches the spec; no correctness findings.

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
| P5.1 State and status machine | done | `tests/unit/graph/test_state.py` (45) | (this commit, branch `phase-5`) | `roc/graph/state.py`: `IncidentState` TypedDict, `ALLOWED_TRANSITIONS`, `assert_transition()`; local `InvalidTransition` pending reconciliation with `HarnessError` (see note above) |
| P5.5 Routing (partial) | done | `tests/unit/graph/test_routing.py` (31) | (this commit, branch `phase-5`) | `roc/graph/routing.py`: every §9.7.4 edge as a pure `(state, config) -> next_node` function; `build.py` deferred until nodes exist |

## Gate results
- Gate P0 — PASS: `make check` green; `roc doctor` prints PASS/WARN/FAIL table (WARNs expected: Phoenix/Ollama not running, no API keys yet); hook self-test exits 2; `git tag phase-0`.
- Gate P1 — PASS: `make check` green (36 tests); `roc config show --faults f30 --healing off` prints merged config + `config_hash`; `roc schema export` writes 25 schemas (≥ 15 required); `git tag phase-1`.
- Gate P2 — PASS: `make check` green (139 passed, 5 skipped); `uv run roc scenario validate --all` → 25/25 valid; `uv run pytest tests/testbed -q` green, 20/20 S-scenarios solvable; `uv run roc world load S01 --run demo && uv run roc tools call fetch_logs --run demo --args '{"job_id":"settlement_batch"}'` → 383 lines including the `FileNotFoundError` signal; `docs/architecture.md` and `docs/testbed.md` written; spec-auditor subagent independently confirmed all P2.1–P2.9 criteria and invariants I3/I6/I7/I10/I12 MET. User signed off 2026-12-04; `data/.frozen` created, `git tag phase-2`.

## Decisions (ADRs)
## Open issues
