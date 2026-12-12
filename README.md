# Resilient Ops Copilot (ROC)

A LangGraph agent, built behind six harness services — durable state & human approval,
memory, context budgeting, a versioned prompt registry, self-healing (retry / circuit
breaker / LLM repair / model fallback), and observability — that resolves synthetic
overnight batch incidents for a fictional financial-services back office ("Drona
FinServ"). It never acts unsupervised: every write it makes requires a hash-bound human
approval, every run is audited with a tamper-evident hash chain, and a kill switch
(`var/HALT`) can block every write instantly.

This is an agentic-harness-engineering capstone, not a product: the incidents, logs,
runbooks, and memory are all synthetic and frozen (`data/.frozen`), and the point of the
project is the *harness* around the agent — proving, with measured evidence, that
approval, idempotency, crash-resume, and fault-tolerance actually hold, not just that the
agent is clever. See `docs/architecture.md` for the full design and `docs/adr/` for why
the load-bearing decisions were made the way they were.

## Quickstart — no API keys, 5 minutes

```bash
git clone <this repo> roc && cd roc
make setup          # uv sync + a quick environment check (roc doctor --warm-cache)
make demo-oracle    # narrates S01 end to end against a fake "always correct" LLM
```

`demo-oracle` runs entirely offline and deterministically — no network call, no cost, no
API key. It walks S01 ("a late NSE obligation file blocks settlement") through the
worked-example fault schedule step by step: a tool timeout and its retry, a missing file,
a memory hit, a malformed diagnosis and its repair, runbook `RB-07`'s plan, the approval
card, execution, verification, and the final report.

Want to see the whole evaluation matrix too, still with no keys?

```bash
make eval-oracle    # all 20 scenarios x {none,f30} x {healing on,off}, oracle mode
make report         # renders docs/evaluation_report.md + charts from that run
```

### The Ops Console

```bash
make console-build          # npm ci && npm run build, once
ROC_LLM_MODE=oracle uv run roc serve
```

Open `http://127.0.0.1:8000`. Start a run from the Incidents page, approve it in the
Approvals inbox, watch the live event timeline and the graph stepper, then look at the
Evaluation page (point it at the run set `make eval-oracle` just produced). The console
is local-only by design (`roc serve` binds `127.0.0.1`) — see "Deploying this" below if
you want it reachable elsewhere.

## Real-LLM quickstart

Oracle mode proves the harness; it says nothing about a real model's judgement. To run
against real providers:

1. Pick a primary model (a free-tier-friendly one works fine — e.g. a Gemini Flash-class
   model) and a secondary from a *different* vendor (the fallback chain in
   `config/models.yaml` is `primary → secondary → local`, and "different vendor" is the
   point — a provider-wide outage shouldn't take down both).
2. Copy `.env.example` to `.env` and fill in `ROC_PRIMARY_MODEL`, `ROC_PRIMARY_KEY_ENV`
   (and the key itself), `ROC_SECONDARY_MODEL`/`ROC_SECONDARY_KEY_ENV`. `.env` is
   gitignored and the harness never logs its contents (CLAUDE.md: never read/print `.env`
   — this is enforced as a convention, not by code, so don't paste keys into chat either).
3. Verify the IDs are actually callable: `uv run roc llm ping` (checks `primary` and
   `secondary`; add `--model local` if you've got Ollama running with
   `qwen2.5:7b-instruct` pulled).
4. `ROC_LLM_MODE=live uv run roc run --scenario S01 --faults f30 --approver auto`

Every run records the model IDs actually served (`models_served` in `runs.jsonl`, the
report's `ai_involvement`), since `primary` can silently fall back to `secondary` or
`local` mid-run.

## Reproducing the evaluation exactly

```bash
ROC_LLM_MODE=oracle ROC_EMBEDDINGS=hash \
  uv run roc eval matrix --faults none,f30 --healing on,off --seed 42 --run-set rs-repro

uv run roc eval report --run-set rs-repro
uv run roc eval gate --run-set rs-repro --oracle
```

- **Seed**: 42 (repeat *r*'s seed is `42 + r`; `--repeats N` for more than one).
- **Cells**: `f0-on`, `f0-off`, `f30-on`, `f30-off` — fault profile × healing, per
  `config/faults.yaml`.
- **Model IDs**: oracle mode uses no real model (`roc/harness/oracle.py` returns ground
  truth directly) — that's the point of reproducing *this* number without needing anyone
  else's API keys. For a real-model reproduction, run the same commands with
  `ROC_LLM_MODE=live` and quote the `models_served` field from the resulting
  `runs.jsonl` — those are the exact IDs that answered.
- **Prompt A/B**: `uv run roc eval prompts --sets v1,v2 --faults f30 --healing on --seed 42`
  (same seeds, cell `f30-on`, resolved rate / diagnosis accuracy / malformed rate / tokens
  / latency per set, plus a McNemar exact p-value).
- **Ablation**: `uv run roc eval ablation --mechanisms retry,breaker,repair,fallback`
  (healing on, one mechanism disabled per cell).
- **Gate thresholds**: `roc eval gate` checks `f30-on` resolved rate ≥ 0.85, uplift over
  `f30-off` ≥ 30pp, approval compliance = 1.0, trace completeness = 1.0, forbidden
  actions = 0, and the crash suite (≥ 5 tests, 0 failures); `--oracle` swaps the first two for a ≥ 19/20
  headline bar and "no run FAILED" (oracle mode removes model-quality variance, so the
  uplift signal isn't meaningful there — see ADR 0006).

`make eval`/`make eval-oracle`/`make eval-prompts`/`make gate`/`make report` wrap the
common invocations; see the Makefile for the exact commands each one runs.

## What's proven, and what isn't (yet)

`PROGRESS.md` is the full build log — one row per step, with the exact commands used to
verify it. The honest summary:

- **Proven in this environment** (`ROC_LLM_MODE=oracle`, no network): 20/20 scenarios
  resolve with the correct root cause and runbook; crash-resume is 5/5 on CR1-CR5 with
  zero repeated side effects (7/7 across the whole `make test-crash` suite); approval
  compliance is structurally 1.0 (I2 is enforced by the executor, not just measured);
  trace completeness is 1.0 (80/80 runs on the `rs-v1-final-3` evidence matrix — every
  `traceable=1` audit event has a span carrying its id); `roc audit verify` is clean on
  every run; the console's golden path (start → approve → `RESOLVED`, and a mid-run crash
  → restart → the recovery sweep alone finishes it) is verified end to end over real
  HTTP. `roc eval gate` passes all six checks.
- **Was a known gap through `v1.0`, closed in `1.0.1`**: trace completeness measured 17/26
  on a real run because five of §9.12.2's spans had never been added. The gate failed on it
  rather than hiding it; it is now implemented and gated. See ADR 0008 (and ADR 0005's
  original "honest cost" note) — the `v1.0` and `1.0.1` evidence run sets are both kept in
  `docs/evidence/` as the before/after.
- **Not run here, needs real provider keys**: the real-LLM matrix and prompt A/B
  (`ROC_LLM_MODE=live`) — same constraint as `roc llm ping`. Oracle-mode numbers measure
  the harness, not model quality (ADR 0006).
- **Click-tested manually at `1.0.2`**: a human worked through the console's golden path
  (start → approve → RESOLVED), a rejection, and the HALT switch, and each was verified
  against the backend afterwards — approving wrote exactly one idempotent action, rejecting
  wrote nothing, and HALT refused a write whose plan had already been approved. That pass
  found two real UI defects, both listed in `PROGRESS.md`. No automated browser test exists.
- **The hosted path is proven locally, not in production**: the Postgres store and
  checkpointer are exercised against a real Postgres (`make test-postgres`), including a
  crash at CR3 resumed by a different process, and the container is built and verified to
  fail closed. Nothing has been deployed to Vercel/Fly/Supabase from this repo — that needs
  accounts, and `docs/deployment.md` is the runbook.

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `make setup` fails on a native dependency (`chromadb`/`onnxruntime`) | Use Python 3.12 (`uv python install 3.12`) — 3.12 has the widest wheel coverage for these. |
| `roc doctor` shows Phoenix/Ollama as WARN | Expected unless you've started them (`docker compose up -d phoenix`, a local Ollama with `qwen2.5:7b-instruct` pulled) — everything else works without either. |
| A unit test tries to hit the network | It shouldn't — file a bug. `make check` must never need `ROC_LLM_MODE=live`; if you're running something manually, set `ROC_LLM_MODE=oracle` or `mock` and `ROC_EMBEDDINGS=hash`. |
| `roc llm ping` fails for `primary`/`secondary` | The model ID in `.env` is stale or the key is wrong/missing — providers rotate free-tier model names; re-verify the exact ID with your provider's current docs. |
| `roc eval gate` fails on trace completeness | The run set wasn't traced. Eval runs force `jsonl` tracing on themselves, so this means the spans aren't where the check looks: re-run the matrix (don't hand-edit `runs.jsonl`) and check `var/eval/<run-set>/runs/.../traces/`. |
| The console shows a blank page or 404s on `/` | Run `make console-build` first — `roc serve` falls back to API-only when `console/dist` doesn't exist yet. |
| `make console-build` fails on `npm ci` | Needs Node ≥ 20 and a lockfile-respecting `npm`; delete `console/node_modules` and retry if a previous partial install is in a bad state. |
| A run is stuck `AWAITING_APPROVAL` forever | That's correct, not a bug, for `--approver human` — `roc approvals list --pending` then `roc approve <id> --by <name>` (or use the console's Approvals inbox). |
| `var/HALT` exists and nothing will write | Intentional kill switch (I13) — `roc unhalt` (or the console's Chaos panel) once whatever triggered it is resolved. |

## Deploying this

`roc serve` binds `127.0.0.1` with no authentication, which is right for one operator at a
keyboard and wrong for anything reachable. The hosted shape splits in three — console on
Vercel, API + worker on Fly, shared state on Supabase Postgres — and **`docs/deployment.md`
is the runbook**, with ADR 0009 (what moves to Postgres and what stays on the worker's disk)
and ADR 0010 (who may approve a write) for the reasoning.

The short version:

```bash
# rehearse the whole Postgres path locally, no accounts needed
make postgres && make test-postgres
ROC_DATABASE_URL=postgresql://roc:roc@127.0.0.1:5433/roc ROC_LLM_MODE=oracle \
  ROC_EMBEDDINGS=hash uv run roc run --scenario S01 --approver auto

docker build -t roc-api:test . && docker run --rm roc-api:test   # refuses: no auth configured
```

Three things worth knowing before you point it at the internet:

- **It fails closed.** `roc serve` exits 2 rather than binding a public address with no
  authentication configured, because an open `/api/approvals` would let anyone approve a
  write — the one thing this system exists to prevent.
- **Vercel cannot host the API.** A run is a multi-second background job owned by a thread
  pool that outlives its HTTP request, and the worker needs a real filesystem for each run's
  `world.db` and the `HALT` marker. Serverless gives neither.
- **`roc eval` never follows `ROC_DATABASE_URL`.** Eval runs keep their own isolated store
  (I10), so the evidence matrix stays reproducible and can't be polluted by — or pollute —
  the deployment.

## Project layout

```
src/roc/        the package (domain, harness, graph, mockenv, knowledge, eval, api, cli)
console/        the Ops Console (React + Vite + TypeScript + Tailwind)
config/         harness.yaml, faults.yaml, models.yaml, prompts.lock.yaml
data/           scenarios, runbooks, memory seed — frozen after P2, never edit
prompts/        versioned prompt YAML (v1, v2)
docs/           architecture, ADRs, governance pack, evaluation report, schemas
tests/          unit / integration / crash (real subprocess) / property (hypothesis)
```

`implementation.md` is the full build plan (phases P0–P11); `PROGRESS.md` is the log of
what actually happened, phase by phase, with every gate's proof commands.
