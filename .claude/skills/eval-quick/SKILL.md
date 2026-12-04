---
name: eval-quick
description: Fast harness regression with the oracle LLM on six representative scenarios and all four matrix cells
disable-model-invocation: true
---
Run `ROC_LLM_MODE=oracle uv run roc eval matrix --scenarios S01,S02,S08,S15,S18,S20 --faults none,f30 --healing on,off --seed 42 --run-set quick`
then `uv run roc eval report --run-set quick --stdout`. Summarise resolved per cell, escalations with reasons,
any FAILED run in a healing-on cell (must be 0), approval compliance and trace completeness. Do not change code.
