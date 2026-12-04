# PROGRESS — Resilient Ops Copilot
Current phase: P3 · Last gate passed: P3 · Next step: P4 (merge phase-3, then rebase phase-4)

> Built on branch `phase-3` in an isolated worktree (`.claude/worktrees/phase-3`, off 92adf60),
> in parallel with P2 and P4 being built by other sessions in/off the main checkout. See
> "Open issues" below for the merge note.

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
| P3.1 harness.db | done | `tests/unit/harness/test_db.py` | (this commit) | `roc/harness/db.py`: WAL mode, `schema_version`, `runs`/`incidents`/`approvals`/`action_log`/`audit_events` via `CREATE TABLE IF NOT EXISTS`, `begin_immediate()` context manager |
| P3.2 Audit log | done | `tests/unit/harness/test_audit.py` → 8 passed | (this commit) | `roc/harness/audit.py`: hash-chained `emit`/`verify`/`tail`/`export`; `roc audit tail\|verify\|export` CLI; manually confirmed `roc audit verify` → OK on 100 synthetic events |
| P3.3 Approvals + action log | done | `tests/unit/harness/test_approvals.py`, `test_action_log.py` → 13 passed | (this commit) | `roc/harness/approvals.py` (pure `build_request`, `ApprovalsStore`: `ensure_requested`/`get_decision`/`record_decision`/`is_approved`/`pending_for`, all backed by the approvals table per I9) + `roc/harness/action_log.py` (`ActionLog.start`/`finish`/`get`) |
| P3.4 Telemetry | done | `tests/unit/harness/test_telemetry.py` → 4 passed | (this commit) | `roc/harness/telemetry.py`: `init_tracing`/`span`/`run_span`/`flush` for modes off/jsonl/phoenix; `JsonlSpanExporter` (append-mode, per `roc.run_id`) + `RunAttributeSpanProcessor` (stamps run_id/thread_id via contextvar at on_start); phoenix mode wires `using_session`, LangChain/LiteLLM instrumentors but isn't exercised by fast tests (no network calls in unit tests) |
| P3.5 Guarded ToolExecutor | done | `tests/unit/harness/test_executor.py` → 8 passed | (this commit) | `roc/harness/registry.py` (Protocols: `ToolSpecProtocol`/`ToolRegistryProtocol`/`ToolRunner`/`RunbookGuard` — P5's `build_deps()` wires the concrete `roc.mockenv` registry in, per the plan), `roc/harness/context.py` (`RunCtx`), `roc/harness/executor.py` (`call_read`/`execute_write`/`notify`: one `tool.call`+`tool.attempt` span and one `tool_called` audit event per call; writes additionally gated by `is_approved(action_hash)`, guarded by `runbooks.assert_step_allowed`, tracked via `action_log` for idempotent replay, and checked against `var/HALT`) |
| P3.6 Invariant tests | done | `tests/unit/harness/test_invariants.py` → 2 passed | (this commit) | AST scans for I6 (no `time.sleep` under `src/roc`) and I1 (the injected `ToolRunner` callback is invoked only from `roc/harness/executor.py`); unapproved-write/approved-write/replay/HALT/runbook-guard coverage lives in `test_executor.py`; tampered-audit-row coverage lives in `test_audit.py` |
| P3 spec-auditor fix | done | `tests/unit/harness/test_executor.py` → 78 passed total | (this commit) | spec-auditor flagged P3.5's "budget counters" and the §9.12.2 `tool.call` span attributes (`roc.event_id`/`roc.outcome`/`roc.attempts`/`roc.sim_latency_ms`) as missing. Added `ToolExecutor.call_counts: dict[ToolKind, int]` (incremented per call, for P5.2's budget check to read) and set all four span attributes in `_call_traced`, correlating `roc.event_id` with the `tool_called` audit row's `event_id` |

## Gate results
- Gate P0 — PASS: `make check` green; `roc doctor` prints PASS/WARN/FAIL table (WARNs expected: Phoenix/Ollama not running, no API keys yet); hook self-test exits 2; `git tag phase-0`.
- Gate P3 — PASS: `make check` green (78 tests); `roc audit verify` -> `OK: 100 events verified` on a freshly seeded 100-event harness.db, and correctly reports `FAIL: audit log tampered at seq=N` on a tampered row; invariant tests green; spec-auditor ran against implementation.md section 8 P3 + 9.8/9.12 + I1/I2/I3/I4/I6/I9/I13 -- one real gap found and fixed (budget counters / 9.12.2 span attributes), two literal pseudocode-signature deviations confirmed non-bugs, I1 AST test's honest scope limitation recorded under Open issues; `git tag phase-3`.
- Gate P1 — PASS: `make check` green (36 tests); `roc config show --faults f30 --healing off` prints merged config + `config_hash`; `roc schema export` writes 25 schemas (≥ 15 required); `git tag phase-1`.

## Decisions (ADRs)
## Open issues
- P3 is being built on branch `phase-3`, off commit 92adf60 (post-P1), isolated from P2's in-progress
  uncommitted work in the main checkout and from a parallel P4 session. `roc/harness/executor.py`
  (P3.5) will be built against small Protocols for the tool registry and runbook guard instead of
  importing `roc.mockenv` directly — P5.2's `build_deps()` is the spec's actual wiring point for the
  concrete registry, so this isn't a workaround, but flag it at merge time in case P2's `ToolSpec`
  shape drifts from the Protocol here.
- `errors.py` (`HarnessError` + subclasses) was created here first; coordinate with the P4 session
  before merging in case of overlapping additions.
- spec-auditor noted two literal-signature deviations from implementation.md's prose, both
  confirmed non-bugs (functionally equivalent, just reordered/widened): `audit.export(conn, out,
  since=0)` vs. the plan's prose `export(since, out)`, and `action_log.finish(key, ok, result)`
  (explicit success flag) vs. the plan's prose `finish(key, result)`. No code change planned.
- The I1 AST test (`test_i1_runner_invoked_only_inside_executor`) is an honestly-scoped proxy: it
  checks the injected `ToolRunner` callback is only invoked from `executor.py`, not a full
  "no module outside roc.harness imports roc.mockenv.tools directly" scan — because `roc.mockenv`
  isn't wired in anywhere yet (see the first open issue above). Replace it with the real scan once
  P5.2's `build_deps()` wires the concrete registry in.
