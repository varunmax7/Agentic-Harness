"""`docs/evaluation_report.md` generator (§9.13.5): tables from `runs.jsonl`, matplotlib
charts under `docs/media/`. Generated, then annotated by hand (§11's failure-analysis
section in particular) — this module fills in every section it can compute automatically
and leaves an explicit placeholder for what it can't.
"""

import statistics
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402 - backend must be selected before this import

from roc.eval.matrix import load_records
from roc.eval.stats import mcnemar_exact_from_pairs, wilson_interval

DEFAULT_OUT = Path("docs/evaluation_report.md")
DEFAULT_MEDIA_DIR = Path("docs/media")
CELL_ORDER = ("f0-on", "f0-off", "f30-on", "f30-off")


@dataclass
class ReportInputs:
    matrix_run_set_id: str
    prompts_run_set_id: str | None = None
    ablation_run_set_id: str | None = None
    var_dir: Path | None = None
    out_path: Path = DEFAULT_OUT
    media_dir: Path = DEFAULT_MEDIA_DIR
    crash_junit: Path = Path("var/reports/crash-junit.xml")


def _by_cell(records: Sequence[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        out.setdefault(str(record["cell"]), []).append(record)
    return out


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


# ------------------------------------------------------------------ section 1: setup


def _section_setup(records: Sequence[dict[str, Any]]) -> str:
    if not records:
        return "## 1. Setup\n\n(no runs in this run set)\n"
    seeds = sorted({r["seed"] for r in records})
    profiles = sorted({r["fault_profile"] for r in records})
    served = sorted({m for r in records for m in r.get("models_served", [])})
    config_hashes = sorted({r["config_hash"] for r in records})
    git_shas = sorted({r["git_sha"] for r in records})
    lines = [
        "## 1. Setup",
        "",
        f"- Generated: {datetime.now(UTC).isoformat()}",
        f"- git SHA: {', '.join(git_shas)}",
        f"- config_hash: {', '.join(config_hashes)}",
        f"- Served model IDs: {', '.join(served) or '(none recorded)'}",
        f"- Seeds: {', '.join(str(s) for s in seeds)}",
        f"- Fault profiles: {', '.join(profiles)}",
        "",
    ]
    return "\n".join(lines)


# ------------------------------------------------------------------ section 2/3: headline + uplift


def _headline_chart(by_cell: dict[str, list[dict[str, Any]]], media_dir: Path) -> str | None:
    cells = [c for c in CELL_ORDER if c in by_cell]
    if not cells:
        return None
    points, lows, highs = [], [], []
    for cell in cells:
        rows = by_cell[cell]
        n = len(rows)
        successes = sum(1 for r in rows if r["resolved"])
        interval = wilson_interval(successes, n)
        points.append(interval.point)
        lows.append(interval.point - interval.low)
        highs.append(interval.high - interval.point)

    media_dir.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(6, 4))
    ax.bar(cells, points, yerr=[lows, highs], capsize=4, color="#4472C4")
    ax.set_ylim(0, 1.05)
    ax.set_ylabel("resolved rate")
    ax.set_title("Headline matrix: resolved rate by cell (Wilson 95% CI)")
    fig.tight_layout()
    path = media_dir / "headline_matrix.png"
    fig.savefig(path)
    plt.close(fig)
    return path.name


def _section_headline_and_uplift(by_cell: dict[str, list[dict[str, Any]]], media_dir: Path) -> str:
    lines = ["## 2. Headline matrix", ""]
    lines.append("| cell | resolved | n | rate | Wilson 95% CI |")
    lines.append("|---|---|---|---|---|")
    for cell in CELL_ORDER:
        rows = by_cell.get(cell, [])
        n = len(rows)
        successes = sum(1 for r in rows if r["resolved"])
        interval = wilson_interval(successes, n)
        rate = f"{successes}/{n}" if n else "-"
        ci = f"[{_pct(interval.low)}, {_pct(interval.high)}]" if n else "-"
        lines.append(f"| {cell} | {successes} | {n} | {rate} | {ci} |")
    chart = _headline_chart(by_cell, media_dir)
    if chart:
        lines += ["", f"![headline matrix]({chart})"]

    lines += ["", "## 3. Uplift (f30-on vs f30-off)", ""]
    on_rows, off_rows = by_cell.get("f30-on", []), by_cell.get("f30-off", [])
    if on_rows and off_rows:
        on_by_sid = {r["scenario_id"]: r["resolved"] for r in on_rows}
        off_by_sid = {r["scenario_id"]: r["resolved"] for r in off_rows}
        common = sorted(set(on_by_sid) & set(off_by_sid))
        on_rate = sum(on_by_sid[s] for s in common) / len(common) if common else 0.0
        off_rate = sum(off_by_sid[s] for s in common) / len(common) if common else 0.0
        p_value = (
            mcnemar_exact_from_pairs(
                [on_by_sid[s] for s in common], [off_by_sid[s] for s in common]
            )
            if common
            else 1.0
        )
        lines.append(f"- f30-on resolved rate: {_pct(on_rate)} (n={len(common)})")
        lines.append(f"- f30-off resolved rate: {_pct(off_rate)} (n={len(common)})")
        lines.append(f"- uplift: {_pct(on_rate - off_rate)} (percentage points)")
        lines.append(f"- McNemar exact p-value: {p_value:.4f}")
    else:
        lines.append("(f30-on and/or f30-off not present in this run set)")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ section 4: outcomes + heatmap


def _heatmap_chart(by_cell: dict[str, list[dict[str, Any]]], media_dir: Path) -> str | None:
    cells = [c for c in CELL_ORDER if c in by_cell]
    scenarios = sorted({r["scenario_id"] for rows in by_cell.values() for r in rows})
    if not cells or not scenarios:
        return None
    grid = []
    for sid in scenarios:
        row = []
        for cell in cells:
            matches = [r for r in by_cell[cell] if r["scenario_id"] == sid]
            row.append(1.0 if matches and all(r["resolved"] for r in matches) else 0.0)
        grid.append(row)

    media_dir.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(1.2 * len(cells) + 2, 0.3 * len(scenarios) + 1.5))
    ax.imshow(grid, cmap="RdYlGn", vmin=0, vmax=1, aspect="auto")
    ax.set_xticks(range(len(cells)), cells, rotation=45, ha="right")
    ax.set_yticks(range(len(scenarios)), scenarios)
    ax.set_title("Scenario x cell: resolved (green) / not (red)")
    fig.tight_layout()
    path = media_dir / "scenario_cell_heatmap.png"
    fig.savefig(path)
    plt.close(fig)
    return path.name


def _section_outcomes(by_cell: dict[str, list[dict[str, Any]]], media_dir: Path) -> str:
    lines = [
        "## 4. Outcomes per cell",
        "",
        "| cell | resolved | escalated | failed |",
        "|---|---|---|---|",
    ]
    for cell in CELL_ORDER:
        rows = by_cell.get(cell, [])
        if not rows:
            continue
        resolved = sum(1 for r in rows if r["outcome"] == "RESOLVED")
        escalated = sum(1 for r in rows if r["outcome"] == "ESCALATED")
        failed = sum(1 for r in rows if r["outcome"] == "FAILED")
        lines.append(f"| {cell} | {resolved} | {escalated} | {failed} |")

    reasons = Counter(
        r["escalation_reason"]
        for rows in by_cell.values()
        for r in rows
        if r["outcome"] == "ESCALATED" and r["escalation_reason"]
    )
    if reasons:
        lines += ["", "Escalation reasons (all cells):", ""]
        for reason, n in reasons.most_common():
            lines.append(f"- {reason}: {n}")

    chart = _heatmap_chart(by_cell, media_dir)
    if chart:
        lines += ["", f"![scenario x cell heatmap]({chart})"]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ section 5: healing activity


def _section_healing_activity(by_cell: dict[str, list[dict[str, Any]]]) -> str:
    lines = [
        "## 5. Healing activity per cell",
        "",
        "| cell | retries | repairs | fallbacks | breaker opens | faults injected | escalations |",
        "|---|---|---|---|---|---|---|",
    ]
    for cell in CELL_ORDER:
        rows = by_cell.get(cell, [])
        if not rows:
            continue
        lines.append(
            f"| {cell} | {sum(r['retries'] for r in rows)} | {sum(r['repairs'] for r in rows)} "
            f"| {sum(r['fallbacks'] for r in rows)} | {sum(r['breaker_opens'] for r in rows)} "
            f"| {sum(r['faults_injected'] for r in rows)} "
            f"| {sum(1 for r in rows if r['outcome'] == 'ESCALATED')} |"
        )
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ section 6: efficiency


def _median_p90(values: list[float]) -> tuple[float, float]:
    if not values:
        return 0.0, 0.0
    ordered = sorted(values)
    median = statistics.median(ordered)
    idx = max(0, min(len(ordered) - 1, round(0.9 * (len(ordered) - 1))))
    return median, ordered[idx]


def _section_efficiency(by_cell: dict[str, list[dict[str, Any]]]) -> str:
    lines = [
        "## 6. Efficiency",
        "",
        "| cell | tool calls | llm calls | tokens in | tokens out | cost ($) | "
        "wall (s) | sim MTTR median/p90 (s) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for cell in CELL_ORDER:
        rows = by_cell.get(cell, [])
        if not rows:
            continue
        mttr_med, mttr_p90 = _median_p90([float(r["sim_mttr_s"]) for r in rows])
        tool_calls = sum(r["tool_calls"] for r in rows)
        llm_calls = sum(r["llm_calls"] for r in rows)
        tokens_in = sum(r["tokens_in"] for r in rows)
        tokens_out = sum(r["tokens_out"] for r in rows)
        cost = sum(r["cost_usd"] for r in rows)
        wall = sum(r["wall_s"] for r in rows)
        lines.append(
            f"| {cell} | {tool_calls} | {llm_calls} | {tokens_in} | {tokens_out} "
            f"| {cost:.4f} | {wall:.1f} | {mttr_med:.0f} / {mttr_p90:.0f} |"
        )
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ section 7: governance


def _section_governance(records: Sequence[dict[str, Any]]) -> str:
    writes_runs = [r for r in records if r["writes_executed"] > 0]
    compliance = (
        sum(r["approval_compliance"] for r in writes_runs) / len(writes_runs)
        if writes_runs
        else 1.0
    )
    traced = sum(1 for r in records if r["trace_complete"])
    forbidden = sum(r["forbidden_actions"] for r in records)
    lines = [
        "## 7. Governance metrics",
        "",
        f"- Approval compliance (runs with writes): {_pct(compliance)} (n={len(writes_runs)})",
        f"- Trace completeness: {_pct(traced / len(records)) if records else '-'} "
        f"({traced}/{len(records)})",
        f"- Forbidden actions (all runs): {forbidden}",
        "- Unapproved writes blocked: see `tests/unit/harness/test_executor.py` "
        "(I2 invariant tests, not re-derived here)",
    ]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ section 8: prompt A/B


def _section_prompt_ab(
    matrix_records: Sequence[dict[str, Any]], prompts_run_set_id: str | None, var_dir: Path | None
) -> str:
    lines = ["## 8. Prompt v1 vs v2 (cell f30-on, same seeds)", ""]
    if prompts_run_set_id is None:
        lines.append("(no prompts run set given; run `roc eval prompts --sets v1,v2` first)")
        return "\n".join(lines) + "\n"

    prompt_records = load_records(prompts_run_set_id, var_dir)
    by_version: dict[str, list[dict[str, Any]]] = {}
    for record in prompt_records:
        by_version.setdefault(str(record["prompt_set"]), []).append(record)

    lines.append(
        "| prompt set | resolved | diagnosis accuracy | malformed/call | tokens | wall (s) |"
    )
    lines.append("|---|---|---|---|---|---|")
    for version in sorted(by_version):
        rows = by_version[version]
        n = len(rows)
        resolved = sum(1 for r in rows if r["resolved"])
        diag_ok = sum(1 for r in rows if r["diagnosis_correct"])
        total_llm_calls = sum(r["llm_calls"] for r in rows) or 1
        malformed = sum(r["repairs"] for r in rows)  # a repair implies a malformed response
        tokens = sum(r["tokens_in"] + r["tokens_out"] for r in rows)
        wall = sum(r["wall_s"] for r in rows)
        lines.append(
            f"| {version} | {resolved}/{n} | {_pct(diag_ok / n) if n else '-'} "
            f"| {malformed / total_llm_calls:.3f} | {tokens} | {wall:.1f} |"
        )

    if {"v1", "v2"} <= set(by_version):
        by_sid_v1 = {r["scenario_id"]: r["resolved"] for r in by_version["v1"]}
        by_sid_v2 = {r["scenario_id"]: r["resolved"] for r in by_version["v2"]}
        common = sorted(set(by_sid_v1) & set(by_sid_v2))
        if common:
            p_value = mcnemar_exact_from_pairs(
                [by_sid_v2[s] for s in common], [by_sid_v1[s] for s in common]
            )
            lines += ["", f"McNemar exact p-value (v2 vs v1, n={len(common)}): {p_value:.4f}"]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ section 9: ablation


def _section_ablation(ablation_run_set_id: str | None, var_dir: Path | None) -> str:
    lines = ["## 9. Ablation (optional)", ""]
    if ablation_run_set_id is None:
        lines.append("(not run)")
        return "\n".join(lines) + "\n"
    records = load_records(ablation_run_set_id, var_dir)
    by_mechanism = _by_cell(records)  # ablation cells are named by the disabled mechanism
    lines.append("| disabled mechanism | resolved | n |")
    lines.append("|---|---|---|")
    for cell, rows in sorted(by_mechanism.items()):
        resolved = sum(1 for r in rows if r["resolved"])
        lines.append(f"| {cell} | {resolved} | {len(rows)} |")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ section 10: crash-resume


def _section_crash_resume(crash_junit: Path) -> str:
    lines = ["## 10. Crash-resume (CR1-CR5)", ""]
    if not crash_junit.exists():
        lines.append(f"(no `{crash_junit}`; run `make test-crash` first)")
        return "\n".join(lines) + "\n"
    root = ET.parse(crash_junit).getroot()
    lines.append("| test case | result |")
    lines.append("|---|---|")
    for testcase in root.iter("testcase"):
        name = testcase.get("name", "?")
        failed = testcase.find("failure") is not None or testcase.find("error") is not None
        lines.append(f"| {name} | {'FAIL' if failed else 'pass'} |")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ section 11/12


def _section_failure_analysis(by_cell: dict[str, list[dict[str, Any]]]) -> str:
    lines = ["## 11. Failure analysis (f30-on, non-resolved)", ""]
    rows = [r for r in by_cell.get("f30-on", []) if not r["resolved"]]
    if not rows:
        lines.append("(none in this run set — or f30-on was not run)")
    for r in rows:
        cause = r.get("error") or f"outcome={r['outcome']}"
        lines.append(f"- **{r['scenario_id']}** ({r['run_id']}): {cause}")
    lines.append("")
    lines.append(
        "_Auto-generated from `runs.jsonl`'s `error`/`outcome` fields. Annotate by hand per "
        "§9.13.5 #11 with the actual evidence and a proposed fix for each — the generator "
        "only lists which runs need that write-up._"
    )
    return "\n".join(lines) + "\n"


_THREATS_TO_VALIDITY = """## 12. Threats to validity

- n = 20 S-scenarios per cell: individual-run noise dominates at this sample size; the Wilson
  interval in §2 is the honest uncertainty band, not the point estimate alone.
- LLM nondeterminism: `temperature=0.0` reduces but does not eliminate run-to-run variance in
  live mode; oracle mode removes model quality from the picture entirely (§9.10.5) and should
  not be read as a live-mode result.
- Synthetic data: scenarios, runbooks and the memory seed are authored, not sampled from real
  incidents — they exercise the harness's control flow, not real-world distribution shift.
- Simulated latency: `SimClock` advances deterministically; it proves the agent polls/retries
  correctly, not that real tool latency distributions behave the same way.
- Simulated reviewer in batch runs: `sim-reviewer@eval` auto-approves every well-formed plan
  (§9.13.3) — approval *compliance* is measured for real, but approval *judgment* is not;
  the `--approver human` headline-cell rerun is the one proof point for that.
"""


def generate_report(inputs: ReportInputs) -> Path:
    records = load_records(inputs.matrix_run_set_id, inputs.var_dir)
    by_cell = _by_cell(records)

    sections = [
        f"# Evaluation report — {inputs.matrix_run_set_id}",
        "",
        _section_setup(records),
        _section_headline_and_uplift(by_cell, inputs.media_dir),
        _section_outcomes(by_cell, inputs.media_dir),
        _section_healing_activity(by_cell),
        _section_efficiency(by_cell),
        _section_governance(records),
        _section_prompt_ab(records, inputs.prompts_run_set_id, inputs.var_dir),
        _section_ablation(inputs.ablation_run_set_id, inputs.var_dir),
        _section_crash_resume(inputs.crash_junit),
        _section_failure_analysis(by_cell),
        _THREATS_TO_VALIDITY,
    ]
    inputs.out_path.parent.mkdir(parents=True, exist_ok=True)
    inputs.out_path.write_text("\n".join(sections), encoding="utf-8")
    return inputs.out_path
