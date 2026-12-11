# Demo script (10 minutes + Q&A)

Per implementation.md §9.16. Every command below was run for real while writing this
report (see `PROGRESS.md`'s P11 entries and `docs/evaluation_report.md`) — this is not a
speculative script.

| Time | Show | Command |
|---|---|---|
| 0:00–1:00 | Problem; the harness = the office around the night-shift engineer; architecture diagram | `docs/architecture.md`'s components diagram, or a slide built from it |
| 1:00–4:00 | Live S01 at 30% faults: retry on the log tool, missing file, memory hit, repaired diagnosis, `RB-07` plan, approval card → approve | `make demo` (interactive approval) or `make demo-oracle` (auto-approved, for a dry run) — or the console's Incidents page |
| 4:00–5:30 | Crash after the rerun → resume → no second approval, `replayed: true`, one rerun in the world | `ROC_LLM_MODE=oracle uv run roc demo --faults demo-f30 --approver auto --crash CR3` then `uv run roc resume <thread>` |
| 5:30–7:00 | Phoenix: trace tree, retries, repair, fallback (S19), breaker (S18) | `docker compose up -d phoenix`, then Phoenix UI at `http://localhost:6006` with `ROC_TRACING=phoenix` set before the run |
| 7:00–8:30 | Evaluation: four-cell matrix with intervals, uplift, prompt A/B, ablation | the console's Evaluation page pointed at `rs-v1-final-3` (headline matrix: `f30-on` 17/20 vs `f30-off` 2/20, +75.0pp uplift, trace completeness 80/80), or `docs/evaluation_report.md` directly |
| 8:30–10:00 | Governance: approvals, `roc audit verify`, inventory card, regulatory mapping | a terminal (`roc approvals list`, `roc audit verify`) plus `docs/governance/` |

## Pre-flight (T−30 min)

```bash
make doctor                               # environment check
docker compose up -d phoenix              # if demoing the trace tree
uv run roc llm ping                       # only if demoing live mode
uv run roc memory stats
# clean var/ except the eval run set you're about to show:
# (back up var/eval/rs-v1-final-3 first if you want to keep it, then clear the rest)
make console-build                        # console/dist must exist before `roc serve`
```

Have this report's recorded video and `docs/evidence/` open in a second tab as the
fallback.

## Fallbacks

- **Provider down** (live-mode demo): switch to `make demo-oracle` and say so out loud —
  oracle mode narrates the identical worked example deterministically, with no network
  call.
- **Laptop fails entirely**: play the recorded video (see "Recorded video" below) and walk
  through `docs/evidence/` and `docs/evaluation_report.md` instead of a live terminal.

## Recorded video — not produced in this environment

§9.16 asks for "a recorded video of crash-resume and fault injection" under `docs/media/`.
**No screen-recording or browser-automation tool was available in the session that wrote
this report** (the same limitation noted in `README.md`'s "what's proven" section and
`docs/final_report.md` §6 for the console's click-test) — so this wasn't produced here,
and isn't fabricated as if it were. To record it yourself, the two minutes worth recording
most are rows 2 and 3 of the table above (the live S01 run at `f30`, and the crash+resume);
`docs/media/{headline_matrix,scenario_cell_heatmap}.png` are the evaluation charts already
produced and committed, if a quick visual is needed without a full recording.
