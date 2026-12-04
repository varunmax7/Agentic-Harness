---
name: gate
description: Run the acceptance gate of one phase of implementation.md and report pass/fail per criterion
argument-hint: "[phase-number]"
disable-model-invocation: true
---
Run every command listed under "Gate P$0" in implementation.md §8. Report each criterion as PASS or FAIL with
evidence (an output excerpt or file path). Do not change source code or tests. End with one overall PASS/FAIL
line and append the result to PROGRESS.md under "Gate results".
