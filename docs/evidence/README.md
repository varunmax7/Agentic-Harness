# Backup evidence

Per implementation.md §9.16's demo pre-flight: "if the laptop fails, play the recorded
video and use the committed run set in `docs/evidence/`." These are the exact `runs.jsonl`
+ `summary.json` files behind `docs/evaluation_report.md` and `docs/final_report.md` §4 —
committed here so the headline numbers survive even if `var/` (gitignored, local-only) is
ever lost or cleared.

| Run set | Kind | What it proves |
|---|---|---|
| `rs-v1-final-3/` | matrix | The current headline numbers *and* `trace_complete` on all 80 runs — the run set behind `docs/evaluation_report.md` and the 6/6 gate (`1.0.1`) |
| `rs-v1-final-2/` | matrix | The same headline numbers at `v1.0`, with `trace_complete` false on all 80 — kept as the "before" half of the trace-completeness fix |
| `rs-prompts-v1-final/` | prompts | v1 vs v2 A/B, `f30-on`, same seeds |
| `rs-ablation-v1-final/` | ablation | retry/breaker/repair/fallback disabled one at a time, `f30-on` |

The two matrix run sets agree run for run on outcomes (`f30-on` 17/20, `f30-off` 2/20, the same
three unresolved scenarios S02/S07/S09) — instrumenting the missing spans changed what is
*recorded* about a run, not what the agent does.

## To reproduce a report from one of these

```bash
mkdir -p var/eval/rs-v1-final-3
cp docs/evidence/rs-v1-final-3/* var/eval/rs-v1-final-3/
uv run roc eval report --run-set rs-v1-final-3 --prompts-run-set rs-prompts-v1-final \
  --ablation-run-set rs-ablation-v1-final --oracle
```

(copy the other two run sets into `var/eval/` the same way first, or drop those two flags).
`roc eval report` reads `runs.jsonl` directly — it doesn't need the per-run `world.db`/
`checkpoints.db` directories those run sets also produced (not committed; `var/` is
gitignored and much larger).
