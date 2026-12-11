# Resilient Ops Copilot — Final Report

*Capstone: Agentic Harness Engineering, Track 1. `1.0.1`. Evidence run `rs-v1-final-3`
(`docs/evaluation_report.md`); `v1.0`'s `rs-v1-final-2` is kept alongside it in
`docs/evidence/` and agrees run for run on every outcome. Fictional entity ("Drona FinServ")
and synthetic data throughout.*

## 1. Problem and approach

Overnight batch failures in a settlement back office page a human engineer who must
diagnose a root cause, pick a remediation from a runbook library, and act — fast, under a
market deadline, usually alone. An LLM agent can plausibly do the diagnosis and planning
part. The hard problem isn't "can an agent propose a fix" — it's *can you trust it to act*,
and prove that trust with evidence rather than a demo.

ROC's approach: build the agent, but spend the majority of the engineering effort on the
**harness around it** — six services (durable state & human approval, memory, context
budgeting, a versioned prompt registry, self-healing, observability) that make the
agent's autonomy bounded and auditable — and then *measure* whether that harness actually
holds under synthetic fault injection, not just assert that it does. Every claim in this
report cites the exact command that produced it.

## 2. Architecture and workflow

A LangGraph `StateGraph` (`roc/graph/`) drives one incident through: `intake →
gather_evidence → recall_memory → diagnose → plan → validate_plan → approval_gate →
execute → verify → write_report`, with `escalate`/`fail` exits at every stage that can't
recover (see `docs/architecture.md` and `docs/graph.mmd` for the full diagram). The graph
pauses at `approval_gate` via LangGraph's `interrupt()`; a human (CLI `roc approve` or the
console's Approvals inbox) decides, and the decision is written to the `approvals` table
*before* anything resumes (ADR 0003) — so a crash anywhere, including mid-approval, never
re-asks a question already answered and never repeats a write already made (ADR 0002).
`SqliteSaver` checkpoints every superstep with `durability="sync"`; `roc resume
<thread_id>`, or the API's startup recovery sweep, continues from the last one.

Everything the agent can do is one of: a `read` tool (always allowed), a `write` tool
(gated — §3), or a `notify` (best-effort, never blocks an outcome). Entry points are a
Typer CLI (`roc`) and a FastAPI + React console (`roc serve`, local-only — §6); both call
the same `Runner`.

## 3. The six harness services

**State & human approval.** Graph state is JSON-only (dict/list/str/int/float/bool/None —
ADR 0001), not live Pydantic models, so it checkpoints cleanly and crosses the
`interrupt()` boundary without custom serialization. Every write action carries a hash
(`action_hash`, computed once at plan time) and a deterministic idempotency key; the
executor checks both independently before calling a tool (ADR 0002) — approved-but-not-yet-
run and run-but-maybe-replayed are different questions, and both have to clear. The
`approvals` table, not whatever payload a resume happens to carry, is the only source of
truth for a decision (ADR 0003, I9).

**Memory.** ChromaDB (ONNX embeddings by default, a deterministic hash embedding for
tests/CI) recalls similar past incidents by alert summary + top error signatures, filtered
to resolved outcomes; resolved runs write themselves back in. Eval runs get an ephemeral,
per-run collection (I10) so a matrix run's memory hits never leak between scenarios.

**Context budgeting.** Each prompt gets a fixed token budget, allocated per section with a
priority order (shrink, then drop, cheapest sections first); a section that's dropped
leaves an explicit `"(omitted: context budget)"` marker rather than silently vanishing, and
a must-keep section that still overflows raises rather than truncating a JSON value a
template can't safely re-parse.

**Prompt registry.** Versioned YAML (`prompts/{triage,diagnose,plan,report}/{v1,v2}.yaml`),
each hashed and recorded per call. New versions are developed only against a held-out dev
set and the safety scenarios (`data/dev_scenarios/`), never against the frozen evaluation
set — §4's A/B is how a version actually gets promoted.

**Self-healing.** Four mechanisms, each with one job, fixed layering (ADR 0007): a
**circuit breaker** gates whether to even try a flaky tool again; **retry** handles
transient failures within a call with deterministic back-off on a simulated clock (ADR
0004, never `time.sleep`); **LLM repair** fixes a malformed structured output (a
deterministic fix, then bounded re-asks); **model fallback** is the last resort, escalating
to a different vendor or a local model only once repair is exhausted. `healing.enabled=
false` disables all four at once, which is exactly the control arm §4's uplift measures
against.

**Observability.** Every run is traced (OTel SDK), exported two ways from the same
pipeline: to Arize Phoenix (the human-facing trace tree) and to a per-run JSONL file (ADR
0005) — the second exists specifically so trace completeness can be *measured*, not just
eyeballed in a UI that might not be running. Every `traceable=1` audit event is emitted
inside the span that carries its id (ADR 0008), which is what makes that measurement come
out at 1.0 rather than approximately-traced.

## 4. Evaluation

Run with `ROC_LLM_MODE=oracle ROC_EMBEDDINGS=hash uv run roc eval matrix --faults none,f30
--healing on,off --seed 42 --run-set rs-v1-final-3` (oracle mode: a deterministic
ground-truth stand-in in place of a real model, so these numbers measure the *harness*,
not model quality — ADR 0006). Full detail: `docs/evaluation_report.md`.

| Cell | Resolved | Wilson 95% CI |
|---|---|---|
| `f0-on` (no faults, healing on) | 20/20 | [83.9%, 100.0%] |
| `f0-off` (no faults, healing off) | 20/20 | [83.9%, 100.0%] |
| `f30-on` (30% fault rate, healing on) | **17/20 (85.0%)** | [64.0%, 94.8%] |
| `f30-off` (30% fault rate, healing off) | 2/20 (10.0%) | [2.8%, 30.1%] |

**Uplift**: +75.0 percentage points (`f30-on` − `f30-off`), McNemar exact p = 0.0001. Both
of this project's headline success criteria (≥17/20 at `f30-on`, ≥30pp uplift) are met with
room to spare. This is the first run set this repository has produced where that number is
real: it predates `phase-8`'s fault/healing wiring being merged into the same line as the
eval matrix, and two counting bugs in the matrix runner's own audit-log queries (fixed this
phase — see `PROGRESS.md`'s `fix(gate)`/`fix(eval)` entries) were silently reporting every
cell as identical and every healing-activity column as zero until now.

**Healing activity, `f30-on`**: 80 `RETRY` events across the 20 runs, zero `REPAIR_*`/
`FALLBACK`/`BREAKER_OPEN` at this seed and fault profile — retry alone is doing the
recovery work here, confirmed independently by **ablation**
(`roc eval ablation --mechanisms retry,breaker,repair,fallback`): disabling retry collapses
`f30-on` to 4/20, while disabling breaker or fallback leaves it unchanged at 17/20;
disabling repair drops it to 15/20. Retry is clearly the load-bearing mechanism at this
fault profile; a higher malformed/outage rate would be needed to meaningfully exercise
repair/fallback/breaker in the measured evidence (§6).

**Prompt A/B** (`roc eval prompts --sets v1,v2`, `f30-on`, same seeds): v1 and v2 both
17/20, identical diagnosis accuracy — expected under oracle mode, since ground truth
bypasses the prompt wording entirely; this A/B needs a `--llm-mode live` run against a real
model to say anything about prompt *quality* rather than harness plumbing.

**Crash-resume** (`make test-crash`): 7/7 — CR1–CR5 (crash before/during/after a write,
before/after an approval decision, after the report is written), a case added in P10 (a real
subprocess crash at the API's `execute` entry point, recovered purely by a second process's
startup sweep, with zero `roc resume` calls), and one added in `1.0.1`: a crash at CR1 with
tracing on, resumed and then approved from a third process, asserting the run is still fully
traced across all three. Every case asserts exactly one side effect per idempotency key
across the crash.

**Governance metrics**: approval compliance 100% (65/65 runs with writes — structural, not
just measured, since I2 is enforced inside the executor); forbidden actions 0 across all
80 runs; **trace completeness 80/80**. All six gate checks pass — at `v1.0` this last one
read 0/80 and failed, which is what `1.0.1` fixed (§6).

## 5. Governance and regulatory mapping

Every write requires a human decision bound to a specific action hash (I2); every decision
and every audit event lives in a hash-chained log `roc audit verify` can prove untampered,
down to the exact sequence number if it isn't. Every run — resolved or escalated — produces
an `IncidentReport` with an `ai_involvement` block (models actually served, prompt
versions, budget, whether a real human or the eval auto-approver decided). The HALT kill
switch blocks every write instantly, independent of any pending approval.

`docs/governance/` maps these controls to four real regulatory sources: the RBI IT
Governance Master Direction, CERT-In's Directions, SEBI's CSCRF, and the RBI FREE-AI
Committee report — the last one's AI incident reporting form (Annexure VI) mapped field by
field to `IncidentReport`/`ai_involvement` (`ai_incident_form_mapping.md`), verified
against the actual report text, not paraphrased from memory. This is illustrative for a
fictional entity, explicitly **not legal advice** — the governance pack says so, repeatedly,
and flags exactly which parts were checked against primary source text and which weren't.

## 6. Limitations and next steps

**Trace completeness — fixed in `1.0.1`, recorded here because the `v1.0` report said it
was the top open item.** §9.12.2's `approval.request`/`approval.decision`/`action.execute`/
`verify.check`/`report.write` spans now exist, `llm.call` carries its `roc.event_id`, and an
eval run traces itself whatever `ROC_TRACING` says (ADR 0008). The measured number went from
0/80 to 80/80 with every outcome in §4 unchanged — the gap was in what the harness
*recorded*, never in what it did. What remains honest about it: completeness proves every
traceable event has a span, not that the span's other attributes are all correct, and the
six Phoenix screenshots of §9.12.5 are still uncaptured (no browser in this environment),
so the UI half of the observability story is asserted from the JSONL, not shown.

**Ablation/repair/fallback/breaker are under-exercised at this fault profile.** A profile
with a higher `llm_malformed_rate`/`llm_outage_rate`, or more repeats, would give repair and
fallback a real chance to fire and make their ablation numbers meaningful rather than
"unchanged from baseline because they never triggered."

**No real-model evidence.** Every number in §4 is oracle mode (ADR 0006) — it proves the
harness, not model judgement. A `ROC_LLM_MODE=live` matrix and prompt A/B, with real
provider keys, is the natural next run; `README.md`'s real-LLM quickstart is the path to it.

**The console wasn't click-tested in a browser.** Its backend contract was verified
exhaustively over real HTTP (start→approve→`RESOLVED`, a hard crash+restart recovering
purely via the startup sweep); the rendered UI itself was built and verified without a
connected browser-automation tool in that session. Worth a manual pass.

**Not deployable on the web as-is, by design.** `roc serve` binds `127.0.0.1` only; state
is local SQLite + a local Chroma directory with no multi-tenant story. See
`docs/architecture.md`'s "Deployment shape" for exactly what would need to change.

**No automatic audit-log pruning.** `retention_days: 180` in `config/harness.yaml` is a
documented policy value; no code deletes anything past that window (`audit_retention.md`).
