# Backup evidence

Per implementation.md §9.16's demo pre-flight: "if the laptop fails, play the recorded
video and use the committed run set in `docs/evidence/`." These are the exact `runs.jsonl`
+ `summary.json` files behind `docs/evaluation_report.md` and `docs/final_report.md` §4 —
committed here so the headline numbers survive even if `var/` (gitignored, local-only) is
ever lost or cleared.

| Run set | Kind | What it proves |
|---|---|---|
| `rs-v1-final-2/` | matrix | The headline numbers: `f30-on` 17/20 (85.0%), `f30-off` 2/20 (10.0%), uplift +75.0pp |
| `rs-prompts-v1-final/` | prompts | v1 vs v2 A/B, `f30-on`, same seeds |
| `rs-ablation-v1-final/` | ablation | retry/breaker/repair/fallback disabled one at a time, `f30-on` |

## To reproduce a report from one of these

```bash
mkdir -p var/eval/rs-v1-final-2
cp docs/evidence/rs-v1-final-2/* var/eval/rs-v1-final-2/
uv run roc eval report --run-set rs-v1-final-2 --prompts-run-set rs-prompts-v1-final \
  --ablation-run-set rs-ablation-v1-final --oracle
```

(copy the other two run sets into `var/eval/` the same way first, or drop those two flags).
`roc eval report` reads `runs.jsonl` directly — it doesn't need the per-run `world.db`/
`checkpoints.db` directories those run sets also produced (not committed; `var/` is
gitignored and much larger).
