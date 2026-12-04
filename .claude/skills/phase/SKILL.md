---
name: phase
description: Execute one phase of implementation.md end to end (plan, steps, gate, audit, tag)
argument-hint: "[phase-number, e.g. 5]"
disable-model-invocation: true
---
Execute phase P$0 of implementation.md.
1. Read CLAUDE.md and PROGRESS.md. Locate sections with `grep -n '^#' implementation.md`, then read only
   "### P$0" in §8 and every §6/§9/§10 section it references, by line range.
2. Check that every earlier gate is recorded as passed in PROGRESS.md. If not, stop and report.
3. Present a plan: per step, the files to create or change, the tests to add, the commands that prove it.
4. For each step in order: tests → implementation → `make check` → the step's Accept commands →
   append a PROGRESS.md row → `git commit -m "feat(P$0.<k>): <summary>"`.
5. Run the phase gate (/gate $0). Fix failures. Never weaken a test or edit frozen data to pass.
6. Ask the spec-auditor subagent to audit phase P$0. Resolve every finding or record it under "Open issues".
7. `git tag phase-$0`. Report: gate table, test counts, open issues, next phase.
