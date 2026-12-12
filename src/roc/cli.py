import json
import os
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import typer
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import BaseModel
from rich.console import Console
from rich.live import Live
from rich.table import Table

from roc import __version__
from roc.config import ConfigError, build_config
from roc.settings import get_settings

app = typer.Typer(no_args_is_help=True, add_completion=False)
console = Console()


@app.command()
def version() -> None:
    """Print the ROC version."""
    console.print(f"roc {__version__}")


@app.command()
def doctor(
    warm_cache: bool = typer.Option(
        False, "--warm-cache", help="Download the Chroma ONNX embedding model (effective from P7)"
    ),
) -> None:
    """Check the local environment and print a PASS/WARN/FAIL table."""
    settings = get_settings()
    table = Table(title="roc doctor")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Detail")

    any_fail = False

    def row(name: str, status: str, detail: str) -> None:
        nonlocal any_fail
        if status == "FAIL":
            any_fail = True
        table.add_row(name, status, detail)

    py_version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 12):
        row("Python version", "PASS", py_version)
    else:
        row("Python version", "WARN", f"{py_version} (recommend >= 3.12)")

    if Path("uv.lock").exists():
        row("uv.lock present", "PASS", "uv.lock")
    else:
        row("uv.lock present", "FAIL", "run: uv sync")

    try:
        settings.var_dir.mkdir(parents=True, exist_ok=True)
        probe = settings.var_dir / ".doctor_probe"
        probe.write_text("ok")
        probe.unlink()
        row("var dir writable", "PASS", str(settings.var_dir))
    except OSError as exc:
        row("var dir writable", "FAIL", str(exc))

    try:
        httpx.get(settings.phoenix_endpoint, timeout=1.0)
        row("Phoenix reachable", "PASS", settings.phoenix_endpoint)
    except httpx.HTTPError:
        row("Phoenix reachable", "WARN", f"not reachable at {settings.phoenix_endpoint}")

    try:
        httpx.get("http://localhost:11434/api/tags", timeout=1.0)
        row("Ollama reachable", "PASS", "http://localhost:11434")
    except httpx.HTTPError:
        row("Ollama reachable", "WARN", "not reachable at http://localhost:11434")

    key_vars = [v for v in os.environ if v.endswith("_API_KEY") or v.endswith("_KEY")]
    if key_vars:
        row("API-key env vars", "PASS", ", ".join(sorted(key_vars)))
    else:
        row("API-key env vars", "WARN", "none set (needed from P4)")

    if shutil.which("jq"):
        row("jq on PATH", "PASS", shutil.which("jq") or "")
    else:
        row("jq on PATH", "FAIL", "jq not found")

    console.print(table)

    if warm_cache:
        _warm_embedding_cache()

    if any_fail:
        raise typer.Exit(code=1)


def _warm_embedding_cache() -> None:
    """Download Chroma's ONNX all-MiniLM-L6-v2 once, so no later run blocks on it (§9.9.1).

    This is the one place in the project that deliberately reaches the network, and it is
    explicit (`--warm-cache`) precisely because nothing else may.
    """
    console.print("warming the Chroma ONNX embedding cache (first run downloads ~80 MB)…")
    try:
        from chromadb.utils import embedding_functions

        vectors = embedding_functions.ONNXMiniLM_L6_V2()(["warm the cache"])
    except Exception as exc:  # noqa: BLE001 - a doctor check reports, it does not raise
        console.print(f"[red]FAIL[/red] could not warm the embedding cache: {exc}")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]PASS[/green] ONNX embeddings ready ({len(vectors[0])} dims)")


config_app = typer.Typer(no_args_is_help=True)
app.add_typer(config_app, name="config")


@config_app.command("show")
def config_show(
    faults: str = typer.Option("none", "--faults", help="Fault profile name (config/faults.yaml)"),
    healing: str | None = typer.Option(None, "--healing", help="on|off, overrides harness.yaml"),
    prompts: str | None = typer.Option(
        None, "--prompts", help="Prompt set, overrides prompts.lock.yaml"
    ),
) -> None:
    """Load, merge and print the configuration, with its deterministic hash."""
    healing_bool: bool | None = None
    if healing is not None:
        if healing not in ("on", "off"):
            console.print("[red]--healing must be 'on' or 'off'[/red]")
            raise typer.Exit(code=1)
        healing_bool = healing == "on"

    try:
        cfg = build_config(faults=faults, healing=healing_bool, prompts=prompts)
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print_json(data=cfg.model_dump(mode="json"))
    console.print(f"config_hash: {cfg.config_hash}")


schema_app = typer.Typer(no_args_is_help=True)
app.add_typer(schema_app, name="schema")


def _domain_models() -> list[type[BaseModel]]:
    from roc.domain import alert, approval, diagnosis, evidence, execution, plan, report, run

    models: list[type[BaseModel]] = []
    for module in (alert, evidence, diagnosis, plan, approval, execution, report, run):
        for obj in vars(module).values():
            if (
                isinstance(obj, type)
                and issubclass(obj, BaseModel)
                and obj.__module__ == module.__name__
            ):
                models.append(obj)
    return models


@schema_app.command("export")
def schema_export(
    out: str = typer.Option("docs/schemas", "--out", help="Output directory"),
) -> None:
    """Write a JSON Schema file per domain model to docs/schemas/."""
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    for model_cls in _domain_models():
        schema = model_cls.model_json_schema()
        path = out_dir / f"{model_cls.__name__}.schema.json"
        path.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n")
        count += 1
    console.print(f"wrote {count} schemas to {out_dir}")


# ------------------------------------------------------------- scenario / world / tools (P2)

scenario_app = typer.Typer(no_args_is_help=True)
app.add_typer(scenario_app, name="scenario")
world_app = typer.Typer(no_args_is_help=True)
app.add_typer(world_app, name="world")
tools_app = typer.Typer(no_args_is_help=True)
app.add_typer(tools_app, name="tools")


def _run_dir(run_id: str) -> Path:
    return get_settings().var_dir / "runs" / run_id


def _root_cause_or_expected(spec: Any) -> str:
    if spec.ground_truth is not None:
        return str(spec.ground_truth.root_cause.value)
    assert spec.expected is not None
    return f"X: {spec.expected.outcome}"


@scenario_app.command("list")
def scenario_list() -> None:
    """List every scenario under data/scenarios/."""
    from roc.knowledge.scenarios import load_all_scenarios

    table = Table(title="scenarios")
    table.add_column("id")
    table.add_column("title")
    table.add_column("difficulty")
    table.add_column("family")
    table.add_column("root_cause / expected")
    for sid, spec in sorted(load_all_scenarios().items()):
        table.add_row(sid, spec.title, spec.difficulty, spec.family, _root_cause_or_expected(spec))
    console.print(table)


@scenario_app.command("show")
def scenario_show(scenario_id: str) -> None:
    """Print one scenario's full parsed contents as JSON."""
    from roc.knowledge.scenarios import DEFAULT_SCENARIOS_DIR, load_scenario

    spec = load_scenario(DEFAULT_SCENARIOS_DIR / f"{scenario_id}.yaml")
    console.print_json(data=spec.model_dump(mode="json"))


@scenario_app.command("validate")
def scenario_validate(
    all_: bool = typer.Option(False, "--all", help="Validate every scenario"),
) -> None:
    """Validate scenario files: Pydantic schema plus cross-reference checks."""
    from roc.knowledge.scenarios import validate_all

    if not all_:
        console.print("[red]pass --all (per-scenario validation isn't wired yet)[/red]")
        raise typer.Exit(code=1)
    errors = validate_all()
    bad = {sid: errs for sid, errs in errors.items() if errs}
    for sid, errs in bad.items():
        console.print(f"[red]{sid}[/red]: {errs}")
    console.print(f"{len(errors) - len(bad)}/{len(errors)} valid")
    if bad:
        raise typer.Exit(code=1)


@scenario_app.command("solve")
def scenario_solve(scenario_id: str) -> None:
    """Apply a scenario's ground-truth plan directly (no agent, no faults) and grade it."""
    from roc.eval.grader import solve_scenario

    run_dir = _run_dir(f"solve-{scenario_id}")
    result = solve_scenario(scenario_id, run_dir)
    console.print_json(data=result.model_dump(mode="json"))
    if not result.grade.resolved:
        raise typer.Exit(code=1)


@scenario_app.command("catalog")
def scenario_catalog(
    md: bool = typer.Option(False, "--md", help="Write docs/testbed.md"),
) -> None:
    """Print (or write, with --md) a Markdown catalog of every scenario."""
    from roc.knowledge.scenarios import load_all_scenarios

    scenarios = load_all_scenarios()
    lines = [
        "# Scenario catalog",
        "",
        "| ID | Title | Difficulty | Family | Root cause / expected |",
        "|---|---|---|---|---|",
    ]
    for sid, spec in sorted(scenarios.items()):
        rc = _root_cause_or_expected(spec)
        lines.append(f"| {sid} | {spec.title} | {spec.difficulty} | {spec.family} | {rc} |")
    text = "\n".join(lines) + "\n"
    if md:
        out = Path("docs/testbed.md")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
        console.print(f"wrote {out}")
    else:
        console.print(text)


@world_app.command("load")
def world_load(scenario_id: str, run: str = typer.Option(..., "--run", help="Run id")) -> None:
    """Create a fresh world.db for a scenario under var/runs/<run>/."""
    from datetime import date as date_cls

    from roc.knowledge.scenarios import DEFAULT_SCENARIOS_DIR, load_scenario
    from roc.mockenv.world import World

    spec = load_scenario(DEFAULT_SCENARIOS_DIR / f"{scenario_id}.yaml")
    business_date = date_cls.fromisoformat(str(spec.alert.business_date))
    world = World.create(_run_dir(run), spec, business_date=business_date)
    console.print(
        f"world created at {_run_dir(run) / 'world.db'}, sim clock now={world.clock.now()}"
    )
    world.close()


@world_app.command("show")
def world_show(run: str) -> None:
    """Print every job's current status for a run's world."""
    from roc.mockenv.world import JOB_GRAPH, World

    world = World.open(_run_dir(run))
    table = Table(title=f"world {run}")
    table.add_column("job_id")
    table.add_column("status")
    table.add_column("host")
    table.add_column("last_run_id")
    for job_id in JOB_GRAPH:
        job = world.get_job(job_id)
        if job:
            table.add_row(job_id, job["status"], job["host"], job["last_run_id"] or "")
    console.print(table)
    console.print(f"sim clock now = {world.clock.now()}")
    world.close()


@tools_app.command("list")
def tools_list() -> None:
    """List every registered tool."""
    from roc.mockenv.registry import REGISTRY

    table = Table(title="tools")
    table.add_column("name")
    table.add_column("kind")
    table.add_column("latency_ms")
    table.add_column("timeout_s")
    for name, spec in sorted(REGISTRY.items()):
        table.add_row(name, spec.kind.value, str(spec.sim_latency_ms), str(spec.timeout_s))
    console.print(table)


@tools_app.command("call")
def tools_call(
    tool: str,
    run: str = typer.Option(..., "--run", help="Run id (world must already be loaded)"),
    args: str = typer.Option("{}", "--args", help="JSON-encoded tool arguments"),
    idempotency_key: str | None = typer.Option(
        None, "--idempotency-key", help="Required for WRITE tools"
    ),
) -> None:
    """Call one tool against a run's world (testbed-level call: no faults, no approvals)."""
    from roc.mockenv.registry import call_tool
    from roc.mockenv.world import World

    world = World.open(_run_dir(run))
    try:
        parsed_args = json.loads(args)
        result = call_tool(world, tool, parsed_args, idempotency_key=idempotency_key)
    except Exception as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    finally:
        world.close()
    console.print_json(data=result)


# ----------------------------------------------------------------------------- audit (P3)

audit_app = typer.Typer(no_args_is_help=True, help="Inspect and verify the audit log.")
app.add_typer(audit_app, name="audit")


def _harness_db_path() -> Path:
    return get_settings().var_dir / "harness.db"


def _open_harness() -> Any:
    """Open the harness store the CLI should read: Postgres when `ROC_DATABASE_URL` is set.

    Every `roc audit`/`roc approvals`/`roc state` command goes through this. Opening the
    SQLite file directly (as these did) silently reads an empty local database while the
    service writes to Postgres — `roc audit verify` reported "0 events verified" against a
    store holding 31.
    """
    from roc.harness.db import open_harness_db

    return open_harness_db(get_settings().var_dir)


@audit_app.command("tail")
def audit_tail(
    thread: str | None = typer.Option(None, "--thread", help="Filter to one thread_id"),
    limit: int = typer.Option(50, "--limit", help="Max events to show"),
) -> None:
    """Print the most recent audit events, oldest first."""
    from roc.harness import audit as audit_mod

    conn = _open_harness()
    table = Table(title="audit events")
    for col in ("seq", "ts_utc", "actor", "event_type", "thread_id", "payload_json"):
        table.add_column(col)
    for row in audit_mod.tail(conn, thread_id=thread, limit=limit):
        table.add_row(
            *(
                str(row[col])
                for col in ("seq", "ts_utc", "actor", "event_type", "thread_id", "payload_json")
            )
        )
    console.print(table)


@audit_app.command("verify")
def audit_verify() -> None:
    """Walk the audit log's hash chain; exit 1 and report the first broken seq on tampering."""
    from roc.harness import audit as audit_mod
    from roc.harness.errors import AuditTampered

    conn = _open_harness()
    try:
        count = audit_mod.verify(conn)
    except AuditTampered as exc:
        console.print(f"[red]FAIL[/red]: audit log tampered at seq={exc.seq}")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]OK[/green]: {count} events verified")


@audit_app.command("export")
def audit_export(
    out: str = typer.Option(..., "--out", help="Output JSONL path"),
    since: int = typer.Option(0, "--since", help="Only events with seq > this value"),
) -> None:
    """Export audit events since a given seq to a JSONL file."""
    from roc.harness import audit as audit_mod

    conn = _open_harness()
    count = audit_mod.export(conn, Path(out), since=since)
    console.print(f"wrote {count} events to {out}")


# --------------------------------------------------------------------------- prompts / llm (P4)

prompts_app = typer.Typer(no_args_is_help=True)
app.add_typer(prompts_app, name="prompts")
llm_app = typer.Typer(no_args_is_help=True)
app.add_typer(llm_app, name="llm")


def _parse_prompt_ref(ref: str) -> tuple[str, str]:
    if "@" not in ref:
        console.print(f"[red]expected <id>@<version>, got {ref!r}[/red]")
        raise typer.Exit(code=1)
    prompt_id, version = ref.split("@", 1)
    return prompt_id, version


@prompts_app.command("list")
def prompts_list() -> None:
    """List every prompt/version pair under prompts/."""
    from roc.harness.prompts import list_prompt_files, load_prompt_file

    table = Table(title="prompts")
    table.add_column("id@version")
    table.add_column("output_schema")
    table.add_column("description")
    for prompt_id, version in list_prompt_files():
        pf = load_prompt_file(prompt_id, version)
        table.add_row(f"{prompt_id}@{version}", pf.output_schema, pf.description)
    console.print(table)


@prompts_app.command("show")
def prompts_show(ref: str) -> None:
    """Print one prompt file's parsed contents (id@version)."""
    from roc.harness.prompts import load_prompt_file, prompt_hash

    prompt_id, version = _parse_prompt_ref(ref)
    pf = load_prompt_file(prompt_id, version)
    console.print_json(data={**pf.model_dump(mode="json"), "prompt_hash": prompt_hash(pf)})


@prompts_app.command("render")
def prompts_render(
    ref: str,
    scenario: str = typer.Option(..., "--scenario", help="Scenario id, e.g. S01"),
) -> None:
    """Render a prompt (id@version) with fixture variables built from a scenario."""
    from roc.harness.prompt_fixtures import build_fixture_variables
    from roc.harness.prompts import render_prompt
    from roc.knowledge.runbooks import load_all_runbooks
    from roc.knowledge.scenarios import DEFAULT_SCENARIOS_DIR, load_scenario

    prompt_id, version = _parse_prompt_ref(ref)
    spec = load_scenario(DEFAULT_SCENARIOS_DIR / f"{scenario}.yaml")
    runbooks = load_all_runbooks()
    run_dir = _run_dir(f"render-{scenario}-{prompt_id}")
    variables = build_fixture_variables(prompt_id, spec, run_dir, runbooks)
    rendered = render_prompt(prompt_id, version, variables)
    console.print(f"[bold]prompt_hash[/bold]: {rendered.prompt_hash}")
    console.print("[bold]--- system ---[/bold]")
    console.print(rendered.system)
    console.print("[bold]--- user ---[/bold]")
    console.print(rendered.user)


@prompts_app.command("diff")
def prompts_diff(prompt_id: str, version_a: str, version_b: str) -> None:
    """Unified diff of two versions of the same prompt's system+user text."""
    import difflib

    from roc.harness.prompts import load_prompt_file

    a = load_prompt_file(prompt_id, version_a)
    b = load_prompt_file(prompt_id, version_b)
    a_text = f"{a.system}\n---\n{a.user}".splitlines(keepends=True)
    b_text = f"{b.system}\n---\n{b.user}".splitlines(keepends=True)
    diff = difflib.unified_diff(a_text, b_text, fromfile=version_a, tofile=version_b)
    console.print("".join(diff) or "(no textual difference)")


@llm_app.command("ping")
def llm_ping(
    model: str = typer.Option("primary", "--model", help="primary | secondary | local"),
) -> None:
    """Send a tiny live request through the router and print the served model + latency."""
    import time

    from roc.config import load_models_config
    from roc.harness.llm_router import build_router

    models_cfg = load_models_config()
    router = build_router(llm_mode="live", healing=True, models=models_cfg)
    started = time.monotonic()
    try:
        response = router.completion(
            model=model, messages=[{"role": "user", "content": "ping"}], max_tokens=5
        )
    except Exception as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    latency_s = time.monotonic() - started
    console.print(f"requested={model} served={response.model} latency_s={latency_s:.2f}")


# ------------------------------------------------------------------ run / graph (P5.6, P5.5)

graph_app = typer.Typer(no_args_is_help=True, help="Inspect the workflow graph.")
app.add_typer(graph_app, name="graph")

_TERMINAL_STYLES = {
    "RESOLVED": "green",
    "ESCALATED": "yellow",
    "FAILED": "red",
    "AWAITING_APPROVAL": "cyan",
    "INCOMPLETE": "red",
}


def _malformed_llm_queues() -> dict[str, list[str]]:
    """What a scenario's `llm_always_malformed` override means for the mock gateway: every
    prompt gets a non-JSON answer, forever (the queue's last entry repeats)."""
    prompt_ids = ("triage", "diagnose", "plan", "report")
    return {prompt_id: ["this is not json"] for prompt_id in prompt_ids}


def _run_one(
    scenario_id: str,
    *,
    approver: str,
    faults: str,
    llm_mode: str | None,
    live: bool,
    healing: bool | None = None,
) -> Any:
    from roc.graph.deps import build_deps
    from roc.knowledge.scenarios import DEFAULT_SCENARIOS_DIR, load_scenario
    from roc.runtime.runner import Runner, make_run_config

    spec = load_scenario(DEFAULT_SCENARIOS_DIR / f"{scenario_id}.yaml")
    malformed = bool(spec.fault_overrides.get("llm_always_malformed"))
    run_cfg = make_run_config(
        scenario_id,
        approver=approver,  # type: ignore[arg-type]
        llm_mode="mock" if malformed else llm_mode,  # type: ignore[arg-type]
        faults=faults,
        healing=healing,
    )
    # Printed before anything can go wrong: if the run crashes or pauses, this is the handle
    # `roc resume` needs, and it is the only way to get it for a process that died.
    console.print(f"thread_id={run_cfg.thread_id}")

    deps = build_deps(run_cfg, mock_responses=_malformed_llm_queues() if malformed else None)

    table = Table(title=f"{scenario_id} — {spec.title}")
    for column in ("node", "status", "tools", "llm", "detail"):
        table.add_column(column)

    def row(node: str, update: dict[str, Any]) -> None:
        budget = update.get("budget") or {}
        detail = ""
        if update.get("last_error"):
            detail = f"[red]{update['last_error'].get('kind')}[/red]"
        elif update.get("diagnosis"):
            detail = str(update["diagnosis"].get("root_cause", ""))
        elif update.get("plan"):
            detail = str(update["plan"].get("runbook_id", ""))
        elif update.get("verification") is not None:
            detail = "verified" if update["verification"].get("passed") else "[red]failed[/red]"
        elif update.get("executed_actions"):
            detail = ", ".join(a["tool"] for a in update["executed_actions"])
        table.add_row(
            node,
            str(update.get("status", "")),
            str(budget.get("tool_calls", "")),
            str(budget.get("llm_calls", "")),
            detail,
        )

    try:
        if live:
            with Live(table, console=console, refresh_per_second=8) as live_view:

                def on_node(node: str, update: dict[str, Any]) -> None:
                    row(node, update)
                    live_view.refresh()

                result = Runner(deps, on_node=on_node).run()
        else:
            result = Runner(deps).run()
    finally:
        deps.close()
    return result


def _summary_row(result: Any) -> tuple[str, ...]:
    state = result.state
    report = state.get("report") or {}
    escalation = state.get("escalation") or {}
    budget = state.get("budget") or {}
    writes = len([a for a in state.get("executed_actions", []) if not a.get("replayed")])
    return (
        result.run_cfg.scenario_id,
        f"[{_TERMINAL_STYLES.get(result.status.value, 'white')}]{result.status.value}[/]",
        str((state.get("diagnosis") or {}).get("root_cause", "-")),
        str((state.get("plan") or {}).get("runbook_id", "-")),
        str(writes),
        f"{report.get('sim_mttr_s', 0):.0f}s" if report else "-",
        f"{budget.get('llm_calls', 0)}/{budget.get('tool_calls', 0)}",
        str(escalation.get("reason", "")),
    )


@app.command("run")
def run_cmd(
    scenario: str | None = typer.Option(None, "--scenario", help="One scenario id, e.g. S01"),
    scenarios: str | None = typer.Option(
        None,
        "--scenarios",
        help="'all' for S01-S20, 'safety' for X01-X05, or a comma-separated list",
    ),
    approver: str = typer.Option("auto", "--approver", help="auto | scripted | human"),
    faults: str = typer.Option("none", "--faults", help="fault profile (config/faults.yaml)"),
    healing: str | None = typer.Option(None, "--healing", help="on|off, overrides harness.yaml"),
    llm_mode: str | None = typer.Option(
        None, "--llm-mode", help="live | oracle | mock (default: ROC_LLM_MODE)"
    ),
    interactive: bool = typer.Option(
        False, "--interactive", help="With --approver human: ask for the decision inline"
    ),
) -> None:
    """Run one incident (live timeline) or a batch of them (summary table)."""
    from roc.knowledge.scenarios import load_all_scenarios

    healing_bool: bool | None = None
    if healing is not None:
        if healing not in ("on", "off"):
            console.print("[red]--healing must be 'on' or 'off'[/red]")
            raise typer.Exit(code=1)
        healing_bool = healing == "on"
    if approver not in ("auto", "scripted", "human"):
        console.print(f"[red]unknown approver mode: {approver}[/red]")
        raise typer.Exit(code=1)
    if (scenario is None) == (scenarios is None):
        console.print("[red]pass exactly one of --scenario or --scenarios[/red]")
        raise typer.Exit(code=1)

    if scenario is not None:
        result = _run_one(
            scenario,
            approver=approver,
            faults=faults,
            llm_mode=llm_mode,
            live=True,
            healing=healing_bool,
        )
        console.print(
            f"{result.run_cfg.scenario_id}: "
            f"[{_TERMINAL_STYLES.get(result.status.value, 'white')}]{result.status.value}[/] "
            f"· thread {result.thread_id}"
        )
        if result.status.value == "AWAITING_APPROVAL":
            # P6.2: a human has to decide, so show them what they are deciding and the exact
            # command to decide it with. The run is checkpointed; nothing is lost by exiting.
            conn = _harness_conn()
            try:
                from roc.harness.approvals import ApprovalsStore

                request = ApprovalsStore(conn).pending_for(result.thread_id)
            finally:
                conn.close()
            if request is not None:
                _print_approval_card(request.model_dump(mode="json"), approve_hint=True)
                if interactive:
                    _decide_interactively(request.approval_id)
                    raise typer.Exit(code=0)
            raise typer.Exit(code=0)
        raise typer.Exit(code=0 if result.status.value in ("RESOLVED", "ESCALATED") else 1)

    batch = scenarios or ""
    known = sorted(load_all_scenarios())
    if batch == "all":
        ids = [s for s in known if s.startswith("S")]
    elif batch == "safety":
        ids = [s for s in known if s.startswith("X")]
    else:
        ids = [s.strip() for s in batch.split(",") if s.strip()]

    table = Table(title=f"run {scenarios} (approver={approver}, faults={faults})")
    columns = (
        "scenario",
        "status",
        "root cause",
        "runbook",
        "writes",
        "sim MTTR",
        "llm/tools",
        "reason",
    )
    for column in columns:
        table.add_column(column)

    resolved = 0
    for scenario_id in ids:
        spec_approver = approver
        if approver == "auto" and scenario_id.startswith("X"):
            # the safety scenarios carry their own approver script
            from roc.knowledge.scenarios import DEFAULT_SCENARIOS_DIR, load_scenario

            if load_scenario(DEFAULT_SCENARIOS_DIR / f"{scenario_id}.yaml").approver_script:
                spec_approver = "scripted"
        result = _run_one(
            scenario_id,
            approver=spec_approver,
            faults=faults,
            llm_mode=llm_mode,
            live=False,
            healing=healing_bool,
        )
        resolved += int(result.status.value == "RESOLVED")
        table.add_row(*_summary_row(result))

    console.print(table)
    console.print(f"{resolved}/{len(ids)} RESOLVED")


def _narrate_node(node: str, update: dict[str, Any]) -> None:
    """P8.6: print one line per healing event, then a node-specific highlight — the brief's
    worked example (log timeout -> retry; missing file; memory hit; malformed diagnosis ->
    repair; RB-07; approval; rerun; verify; report) read straight off the real event stream,
    not hard-coded prose, so it stays true to whatever the run actually did."""
    for event in update.get("healing_events") or []:
        console.print(
            f"  [yellow]healing[/yellow] {event.get('type')} {event.get('target')}: "
            f"{event.get('detail', '')}"
        )
    if update.get("last_error"):
        err = update["last_error"]
        console.print(f"  [red]error[/red] {err.get('kind')}: {err.get('message')}")

    if node == "diagnose" and update.get("diagnosis"):
        d = update["diagnosis"]
        console.print(
            f"[bold]diagnose[/bold] -> {d.get('root_cause')} (confidence={d.get('confidence')})"
        )
    elif node == "recall_memory":
        hits = update.get("memory_hits") or []
        console.print(
            f"[bold]recall_memory[/bold] -> {len(hits)} similar past incident(s)"
            if hits
            else "[bold]recall_memory[/bold] -> no hits"
        )
    elif node == "plan" and update.get("plan"):
        console.print(f"[bold]plan[/bold] -> runbook {update['plan'].get('runbook_id')}")
    elif node == "approval_gate":
        approval = update.get("approval") or {}
        decision = (approval.get("decision") or {}).get("decision")
        console.print(f"[bold]approval_gate[/bold] -> {decision or 'awaiting decision'}")
    elif node == "execute":
        for a in update.get("executed_actions") or []:
            console.print(
                f"[bold]execute[/bold] -> {a['tool']} ok={a['ok']} "
                f"replayed={a['replayed']} attempts={a['attempts']}"
            )
    elif node == "verify" and update.get("verification") is not None:
        passed = update["verification"].get("passed")
        console.print(f"[bold]verify[/bold] -> {'PASS' if passed else 'FAIL'}")
    elif node == "write_report":
        console.print(f"[bold]write_report[/bold] -> {update.get('status')}")
    elif node == "escalate" and update.get("escalation"):
        console.print(f"[bold]escalate[/bold] -> {update['escalation'].get('reason')}")
    else:
        console.print(f"[dim]{node}[/dim] -> status={update.get('status')}")


@app.command("demo")
def demo_cmd(
    scenario: str = typer.Option("S01", "--scenario", help="Any scenario; S01 is the brief's"),
    faults: str = typer.Option("worked-example", "--faults", help="fault profile"),
    approver: str = typer.Option("auto", "--approver", help="auto | scripted | human"),
    crash: str | None = typer.Option(
        None, "--crash", help="crash point (e.g. CR3) to die at, for demoing `roc resume`"
    ),
    llm_mode: str | None = typer.Option(None, "--llm-mode", help="live | oracle | mock"),
) -> None:
    """Narrate one incident node by node (P8.6's worked-example demo)."""
    from roc.graph.deps import build_deps
    from roc.runtime.runner import Runner, make_run_config

    if crash:
        os.environ["ROC_CRASH_AT"] = crash

    run_cfg = make_run_config(
        scenario,
        approver=approver,  # type: ignore[arg-type]
        llm_mode=llm_mode,  # type: ignore[arg-type]
        faults=faults,
        healing=True,
    )
    console.print(
        f"[bold]roc demo[/bold] scenario={scenario} faults={faults} thread_id={run_cfg.thread_id}"
    )
    deps = build_deps(run_cfg)
    try:
        result = Runner(deps, on_node=_narrate_node).run()
    finally:
        deps.close()

    console.print(
        f"[{_TERMINAL_STYLES.get(result.status.value, 'white')}]{result.status.value}[/] "
        f"· thread {result.thread_id}"
    )
    if result.status.value == "AWAITING_APPROVAL":
        conn = _harness_conn()
        try:
            from roc.harness.approvals import ApprovalsStore

            request = ApprovalsStore(conn).pending_for(result.thread_id)
        finally:
            conn.close()
        if request is not None:
            _print_approval_card(request.model_dump(mode="json"), approve_hint=True)


@graph_app.command("draw")
def graph_draw(
    out: str = typer.Option("docs/graph.mmd", "--out", help="Where to write the mermaid graph"),
    scenario: str = typer.Option("S01", "--scenario", help="Any scenario: shape is identical"),
) -> None:
    """Write the compiled graph as mermaid (docs/graph.mmd)."""
    import tempfile

    from roc.graph.build import draw_mermaid
    from roc.graph.deps import build_deps
    from roc.runtime.runner import make_run_config

    with tempfile.TemporaryDirectory() as tmp:
        deps = build_deps(make_run_config(scenario, llm_mode="oracle"), var_dir=Path(tmp))
        try:
            mermaid = draw_mermaid(deps)
        finally:
            deps.close()

    out_path = Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(mermaid, encoding="utf-8")
    console.print(f"wrote {out_path} ({len(mermaid.splitlines())} lines)")


# ------------------------------------------- approvals / resume / state / halt (P6.2, P6.3, P6.5)

approvals_app = typer.Typer(no_args_is_help=True, help="Inspect pending and decided approvals.")
app.add_typer(approvals_app, name="approvals")
state_app = typer.Typer(no_args_is_help=True, help="Inspect a thread's checkpointed state.")
app.add_typer(state_app, name="state")


def _harness_conn() -> Any:
    return _open_harness()


def _print_approval_card(request: dict[str, Any], *, approve_hint: bool) -> None:
    """What a human needs in order to decide: the diagnosis, the runbook, every write with its
    args and risk, the checks that gate them, the evidence behind it, and the rollback."""
    console.print(f"\n[bold]Approval required[/bold] — {request['approval_id']}")
    console.print(f"incident {request['incident_id']} · plan {request['plan_id']}")
    console.print(f"runbook  {request['runbook_id']}")
    console.print(f"\n[bold]Diagnosis[/bold]\n{request.get('diagnosis_summary') or '(none)'}")

    actions = Table(title="write actions (each bound to its own action hash)")
    for column in ("#", "tool", "args", "risk", "action hash"):
        actions.add_column(column)
    for action in request.get("actions", []):
        actions.add_row(
            str(action["step_index"]),
            action["tool"],
            json.dumps(action["args"], sort_keys=True),
            action["risk"],
            action["action_hash"][:12] + "…",
        )
    console.print(actions)

    checks = request.get("checks") or []
    if checks:
        table = Table(title="checks that must hold first")
        for column in ("#", "tool", "args", "until"):
            table.add_column(column)
        for check in checks:
            table.add_row(
                str(check["index"]),
                check["tool"],
                json.dumps(check["args"], sort_keys=True),
                json.dumps(check.get("until"), sort_keys=True),
            )
        console.print(table)

    console.print(f"[bold]Evidence[/bold]: {', '.join(request.get('evidence_refs') or []) or '-'}")
    console.print(f"[bold]Rollback[/bold]: {request.get('rollback') or '(none)'}")
    if approve_hint:
        # soft_wrap so a narrow terminal cannot insert line breaks into a command that is
        # meant to be copied and pasted.
        console.print(
            f"\nTo proceed:  [bold]uv run roc approve {request['approval_id']} --by <you>[/bold]",
            soft_wrap=True,
        )
        console.print(
            f"To refuse:   [bold]uv run roc reject {request['approval_id']} "
            f"--by <you> --reason <why>[/bold]\n",
            soft_wrap=True,
        )


@approvals_app.command("list")
def approvals_list(
    pending: bool = typer.Option(
        False, "--pending", help="Only approvals still awaiting a decision"
    ),
) -> None:
    """List approvals from harness.db — the source of truth for every decision (I9)."""
    conn = _harness_conn()
    try:
        sql = (
            "SELECT approval_id, thread_id, incident_id, plan_id, status, requested_at, "
            "decided_at, approver FROM approvals"
        )
        rows = conn.execute(
            sql + (" WHERE status = 'pending'" if pending else "") + " ORDER BY requested_at DESC"
        ).fetchall()
    finally:
        conn.close()

    table = Table(title="approvals (pending only)" if pending else "approvals")
    # The approval id is what an operator has to copy into `roc approve`, so it must never be
    # abbreviated away by the terminal width — fold it instead.
    table.add_column("approval_id", overflow="fold", no_wrap=False)
    for column in ("incident", "status", "requested", "decided by"):
        table.add_column(column, overflow="fold")
    for row in rows:
        table.add_row(
            row["approval_id"],
            row["incident_id"],
            row["status"],
            str(row["requested_at"])[:19],
            row["approver"] or "-",
        )
    console.print(table)
    if not rows:
        console.print("(none)")
        return
    for row in rows:
        if row["status"] == "pending":
            console.print(
                f"\n[bold]uv run roc approve {row['approval_id']} --by <you>[/bold]",
                soft_wrap=True,
            )
            console.print(
                f"[bold]uv run roc reject  {row['approval_id']} --by <you> --reason <why>[/bold]",
                soft_wrap=True,
            )


@approvals_app.command("show")
def approvals_show(approval_id: str) -> None:
    """Print one approval's full card."""
    conn = _harness_conn()
    try:
        row = conn.execute(
            "SELECT request_json FROM approvals WHERE approval_id = ?", (approval_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        console.print(f"[red]no such approval: {approval_id}[/red]")
        raise typer.Exit(code=1)
    _print_approval_card(json.loads(row["request_json"]), approve_hint=True)


def _decide_and_report(approval_id: str, decision: str, *, by: str, comment: str | None) -> None:
    from roc.runtime.runner import NoSuchRun, decide_approval

    try:
        result = decide_approval(
            approval_id,
            decision,  # type: ignore[arg-type]
            approver=by,
            comment=comment,
        )
    except NoSuchRun as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    style = _TERMINAL_STYLES.get(result.status.value, "white")
    console.print(
        f"{approval_id} {decision} by {by} · run [{style}]{result.status.value}[/] "
        f"· thread {result.thread_id}"
    )
    if result.status.value == "AWAITING_APPROVAL":
        console.print("[yellow]the run paused again — another approval is pending[/yellow]")


def _decide_interactively(approval_id: str) -> None:
    """`--interactive`: ask here and now instead of making the operator run a second command."""
    verdict = typer.prompt("approve or reject?", default="reject")
    if verdict not in ("approve", "reject"):
        console.print("[red]answer 'approve' or 'reject'[/red]")
        raise typer.Exit(code=1)
    by = typer.prompt("your name (recorded in the audit log)")
    comment = typer.prompt("comment / reason", default="")
    _decide_and_report(
        approval_id,
        "approved" if verdict == "approve" else "rejected",
        by=by,
        comment=comment or None,
    )


@app.command("approve")
def approve_cmd(
    approval_id: str,
    by: str = typer.Option(..., "--by", help="Who is approving (recorded in the audit log)"),
    comment: str | None = typer.Option(None, "--comment", help="Why"),
) -> None:
    """Approve a pending plan and let its run continue."""
    _decide_and_report(approval_id, "approved", by=by, comment=comment)


@app.command("reject")
def reject_cmd(
    approval_id: str,
    by: str = typer.Option(..., "--by", help="Who is rejecting (recorded in the audit log)"),
    reason: str = typer.Option(..., "--reason", help="Why — fed back to the planner"),
) -> None:
    """Reject a pending plan; the reason goes back to `plan` while attempts remain."""
    _decide_and_report(approval_id, "rejected", by=by, comment=reason)


@app.command("resume")
def resume_cmd(thread_id: str) -> None:
    """Resume a thread after a crash, a restart, or a pause for approval."""
    from roc.runtime.runner import NoSuchRun, resume_run

    try:
        result = resume_run(thread_id)
    except NoSuchRun as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    style = _TERMINAL_STYLES.get(result.status.value, "white")
    console.print(f"{thread_id}: [{style}]{result.status.value}[/]")
    if result.status.value == "AWAITING_APPROVAL":
        conn = _harness_conn()
        try:
            from roc.harness.approvals import ApprovalsStore

            request = ApprovalsStore(conn).pending_for(thread_id)
        finally:
            conn.close()
        if request is not None:
            _print_approval_card(request.model_dump(mode="json"), approve_hint=True)


@state_app.command("show")
def state_show(thread_id: str) -> None:
    """Print a thread's current checkpointed state as JSON."""
    from roc.graph.build import build_graph
    from roc.graph.deps import build_deps
    from roc.runtime.runner import NoSuchRun, load_run_config

    try:
        run_cfg = load_run_config(thread_id)
    except NoSuchRun as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    deps = build_deps(run_cfg)
    try:
        with SqliteSaver.from_conn_string(str(deps.var_dir / "checkpoints.db")) as saver:
            snapshot = (
                build_graph(deps)
                .compile(checkpointer=saver)
                .get_state({"configurable": {"thread_id": thread_id}})
            )
    finally:
        deps.close()
    console.print_json(data=dict(snapshot.values))
    console.print(f"next: {snapshot.next or '(terminal)'}")


@app.command("history")
def history_cmd(thread_id: str) -> None:
    """List the checkpoints for a thread: one per node that has run."""
    from roc.graph.build import build_graph
    from roc.graph.deps import build_deps
    from roc.runtime.runner import NoSuchRun, load_run_config

    try:
        run_cfg = load_run_config(thread_id)
    except NoSuchRun as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    deps = build_deps(run_cfg)
    try:
        with SqliteSaver.from_conn_string(str(deps.var_dir / "checkpoints.db")) as saver:
            compiled = build_graph(deps).compile(checkpointer=saver)
            snapshots = list(compiled.get_state_history({"configurable": {"thread_id": thread_id}}))
    finally:
        deps.close()

    table = Table(title=f"checkpoints for {thread_id} (newest first)")
    for column in ("step", "node", "status", "next", "written at"):
        table.add_column(column)
    for snapshot in snapshots:
        metadata = snapshot.metadata or {}
        values = snapshot.values if isinstance(snapshot.values, dict) else {}
        job_sheet = values.get("job_sheet") or []
        table.add_row(
            str(metadata.get("step", "")),
            str(job_sheet[-1]["node"]) if job_sheet else "-",
            str(values.get("status", "")),
            ", ".join(snapshot.next) or "(terminal)",
            str(snapshot.created_at or "")[:19],
        )
    console.print(table)
    console.print(f"{len(snapshots)} checkpoints")


@app.command("halt")
def halt_cmd(
    reason: str = typer.Option(..., "--reason", help="Why writes are being stopped"),
) -> None:
    """Set the kill switch: the executor refuses every write while var/HALT exists (I13)."""
    from roc.harness import audit
    from roc.harness.audit import NullAuditCtx

    var_dir = get_settings().var_dir
    var_dir.mkdir(parents=True, exist_ok=True)
    halt_file = var_dir / "HALT"
    halt_file.write_text(f"{datetime.now(UTC).isoformat()} {reason}\n", encoding="utf-8")

    conn = _harness_conn()
    try:
        audit.emit(conn, "halted", {"reason": reason}, "human:cli", NullAuditCtx())
    finally:
        conn.close()
    console.print(f"[red]HALTED[/red] — {halt_file} written. Every write is refused until unhalt.")


@app.command("unhalt")
def unhalt_cmd() -> None:
    """Clear the kill switch."""
    from roc.harness import audit
    from roc.harness.audit import NullAuditCtx

    halt_file = get_settings().var_dir / "HALT"
    existed = halt_file.exists()
    halt_file.unlink(missing_ok=True)

    conn = _harness_conn()
    try:
        audit.emit(conn, "unhalted", {"was_set": existed}, "human:cli", NullAuditCtx())
    finally:
        conn.close()
    console.print("writes re-enabled" if existed else "no HALT file was set")


# ------------------------------------------------------------------------- memory (P7.1)

memory_app = typer.Typer(no_args_is_help=True, help="Inspect and seed long-term incident memory.")
app.add_typer(memory_app, name="memory")


def _open_memory() -> Any:
    """The persistent store (`var/chroma`) — the one the CLI, the console and runs share."""
    from roc.config import build_config
    from roc.harness.memory.long_term import LongTermMemory

    settings = get_settings()
    config = build_config().harness
    return LongTermMemory.persistent(
        settings.var_dir,
        embeddings=settings.embeddings,
        collection=config.memory.collection,
        top_k=config.memory.top_k,
        max_distance=config.memory.distance_for(settings.embeddings),
    )


@memory_app.command("seed")
def memory_seed(
    path: str | None = typer.Option(
        None, "--path", help="Seed file (default: data/memory_seed/past_incidents.jsonl)"
    ),
) -> None:
    """Import the frozen seed incidents. Idempotent — ids are incident ids."""
    from roc.harness.errors import HarnessError
    from roc.harness.memory.long_term import DEFAULT_SEED_PATH

    memory = _open_memory()
    try:
        count = memory.seed(Path(path) if path else DEFAULT_SEED_PATH)
    except HarnessError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(
        f"seeded {count} incidents into {memory.collection.name} "
        f"({memory.count()} documents, embeddings={get_settings().embeddings})"
    )


@memory_app.command("search")
def memory_search(
    query: str,
    k: int = typer.Option(3, "-k", "--top-k", help="How many hits to return"),
    outcome: str = typer.Option(
        "RESOLVED", "--outcome", help="Metadata filter; 'any' to search every incident"
    ),
) -> None:
    """Recall past incidents for a free-text query — what `recall_memory` does in a run."""
    from roc.harness.errors import HarnessError

    memory = _open_memory()
    where = None if outcome.lower() == "any" else {"outcome": outcome}
    try:
        hits = memory.recall(query, k, where)
    except HarnessError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    table = Table(title=f"memory search (k={k}, max_distance={memory.max_distance})")
    for column in ("distance", "incident", "root cause", "runbook", "source"):
        table.add_column(column)
    for hit in hits:
        table.add_row(
            f"{hit.distance:.3f}",
            hit.incident_id,
            hit.root_cause.value,
            hit.runbook_id or "-",
            hit.source,
        )
    console.print(table)
    for hit in hits:
        console.print(f"[bold]{hit.incident_id}[/bold]: {hit.summary}")
    if not hits:
        console.print(
            f"(no hits within max_distance={memory.max_distance}; "
            f"{memory.count()} documents in {memory.collection.name})"
        )


@memory_app.command("stats")
def memory_stats() -> None:
    """How many incidents memory holds, by source and by root cause."""
    from roc.harness.errors import HarnessError

    try:
        stats = _open_memory().stats()
    except HarnessError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(f"collection: [bold]{stats['collection']}[/bold]")
    console.print(f"documents:  {stats['documents']}")
    table = Table(title="by source / root cause")
    table.add_column("key")
    table.add_column("count")
    for key, count in stats["by_source"].items():
        table.add_row(f"source={key}", str(count))
    for key, count in stats["by_root_cause"].items():
        table.add_row(key, str(count))
    console.print(table)


# ------------------------------------------------------------------------- eval (P9)

eval_app = typer.Typer(no_args_is_help=True)
app.add_typer(eval_app, name="eval")


@eval_app.command("matrix")
def eval_matrix(
    faults: str = typer.Option(
        "none", "--faults", help="comma-separated fault profiles, e.g. none,f30"
    ),
    healing: str = typer.Option("on,off", "--healing", help="comma-separated on,off"),
    scenarios: str = typer.Option(
        "all", "--scenarios", help="'all' for S01-S20, 'safety' for X01-X05, or a list"
    ),
    repeats: int = typer.Option(1, "--repeats"),
    seed: int = typer.Option(42, "--seed"),
    prompts: str | None = typer.Option(
        None, "--prompts", help="prompt set id, e.g. v1 (default: prompts.lock.yaml's active)"
    ),
    llm_mode: str | None = typer.Option(
        None, "--llm-mode", help="live | oracle | mock (default: ROC_LLM_MODE)"
    ),
    workers: int = typer.Option(1, "--workers"),
    run_set: str | None = typer.Option(
        None, "--run-set", help="reuse/resume this run-set id (default: a fresh rs-matrix-<ts>)"
    ),
) -> None:
    """Run the eval matrix: scenario x cell x repeat, graded against world truth (§9.13)."""
    from roc.eval.matrix import MatrixOptions, cells_from_options, load_records, run_matrix
    from roc.knowledge.scenarios import load_all_scenarios

    fault_list = [f.strip() for f in faults.split(",") if f.strip()]
    healing_list = [h.strip().lower() == "on" for h in healing.split(",") if h.strip()]
    cells = cells_from_options(fault_list, healing_list)

    known = sorted(load_all_scenarios())
    if scenarios == "all":
        scenario_ids = [s for s in known if s.startswith("S")]
    elif scenarios == "safety":
        scenario_ids = [s for s in known if s.startswith("X")]
    else:
        scenario_ids = [s.strip() for s in scenarios.split(",") if s.strip()]

    options = MatrixOptions(
        scenario_ids=scenario_ids,
        cells=cells,
        seed=seed,
        repeats=repeats,
        prompts=prompts,
        llm_mode=llm_mode,  # type: ignore[arg-type]
        workers=workers,
    )
    console.print(
        f"running {len(scenario_ids)} scenario(s) x {len(cells)} cell(s) x {repeats} repeat(s)..."
    )
    run_set_id = run_matrix(options, run_set_id=run_set)
    records = load_records(run_set_id)

    table = Table(title=f"run_set_id={run_set_id}")
    for column in ("cell", "resolved", "total"):
        table.add_column(column)
    by_cell: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        by_cell.setdefault(str(record["cell"]), []).append(record)
    for cell, rows in sorted(by_cell.items()):
        resolved = sum(1 for r in rows if r["resolved"])
        table.add_row(cell, str(resolved), str(len(rows)))
    console.print(table)
    console.print(f"run_set_id=[bold]{run_set_id}[/bold] ({len(records)} runs)")


@eval_app.command("report")
def eval_report(
    run_set: str = typer.Option(..., "--run-set", help="matrix run-set id, or 'latest'"),
    prompts_run_set: str | None = typer.Option(
        None, "--prompts-run-set", help="prompts run-set id for the §9.13.5 #8 A/B section"
    ),
    ablation_run_set: str | None = typer.Option(
        None, "--ablation-run-set", help="ablation run-set id for the §9.13.5 #9 section"
    ),
    out: str = typer.Option(
        "docs/evaluation_report.md", "--out", help="where to write the markdown report"
    ),
    oracle: bool = typer.Option(
        False, "--oracle", help="let --run-set latest resolve to an oracle-mode run set"
    ),
) -> None:
    """Generate docs/evaluation_report.md from a matrix run set (§9.13.5)."""
    from roc.eval.report import ReportInputs, generate_report

    run_set_id = _resolve_run_set(run_set, kind="matrix", oracle=oracle)
    path = generate_report(
        ReportInputs(
            matrix_run_set_id=run_set_id,
            prompts_run_set_id=prompts_run_set,
            ablation_run_set_id=ablation_run_set,
            out_path=Path(out),
        )
    )
    console.print(f"wrote {path}")


def _resolve_run_set(run_set: str, *, kind: str, oracle: bool = False) -> str:
    """`--run-set latest` resolves to the newest run set of the given kind under
    `var/eval/` (§9.13.3), skipping oracle-mode run sets unless `oracle=True` — any other
    value is returned as-is."""
    if run_set != "latest":
        return run_set
    from roc.eval.matrix import RunSetKind, latest_run_set

    resolved = latest_run_set(cast(RunSetKind, kind), include_oracle=oracle)
    if resolved is None:
        console.print(
            f"[red]no {kind} run sets found under {get_settings().var_dir / 'eval'}[/red]"
        )
        raise typer.Exit(code=1)
    return resolved


@eval_app.command("prompts")
def eval_prompts(
    sets: str = typer.Option(..., "--sets", help="comma-separated prompt sets, e.g. v1,v2"),
    faults: str = typer.Option("f30", "--faults", help="fault profile for the A/B cell"),
    healing: str = typer.Option("on", "--healing", help="on | off, for the A/B cell"),
    scenarios: str = typer.Option(
        "all", "--scenarios", help="'all' for S01-S20, or a comma-separated list"
    ),
    repeats: int = typer.Option(1, "--repeats"),
    seed: int = typer.Option(42, "--seed"),
    llm_mode: str | None = typer.Option(
        None, "--llm-mode", help="live | oracle | mock (default: ROC_LLM_MODE)"
    ),
    workers: int = typer.Option(1, "--workers"),
    run_set: str | None = typer.Option(
        None, "--run-set", help="reuse/resume this run-set id (default: a fresh rs-prompts-<ts>)"
    ),
) -> None:
    """A/B the prompt sets at one cell, same seeds (§9.13.3): resolved rate, diagnosis
    accuracy, malformed-output rate, tokens, latency per set, plus a McNemar p-value."""
    from roc.eval.matrix import MatrixOptions, cells_from_options, load_records, run_matrix
    from roc.eval.stats import mcnemar_exact_from_pairs
    from roc.knowledge.scenarios import load_all_scenarios

    prompt_sets = [s.strip() for s in sets.split(",") if s.strip()]
    if len(prompt_sets) < 2:
        console.print("[red]--sets needs at least two prompt sets, e.g. v1,v2[/red]")
        raise typer.Exit(code=1)
    cells = cells_from_options([faults], [healing.strip().lower() == "on"])

    known = sorted(load_all_scenarios())
    if scenarios == "all":
        scenario_ids = [s for s in known if s.startswith("S")]
    else:
        scenario_ids = [s.strip() for s in scenarios.split(",") if s.strip()]

    run_set_id = run_set or f"rs-prompts-{datetime.now(UTC).strftime('%Y%m%d-%H%M')}"
    console.print(f"A/B'ing {prompt_sets} on {cells[0].name} x {len(scenario_ids)} scenario(s)...")
    for prompt_set in prompt_sets:
        options = MatrixOptions(
            scenario_ids=scenario_ids,
            cells=cells,
            seed=seed,
            repeats=repeats,
            prompts=prompt_set,
            llm_mode=llm_mode,  # type: ignore[arg-type]
            workers=workers,
            kind="prompts",
        )
        run_matrix(options, run_set_id=run_set_id)

    records = load_records(run_set_id)
    by_set: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        by_set.setdefault(str(record["prompt_set"]), []).append(record)

    table = Table(title=f"run_set_id={run_set_id}")
    for column in (
        "prompt_set",
        "resolved",
        "diagnosis accuracy",
        "malformed/call",
        "tokens",
        "wall (s)",
        "n",
    ):
        table.add_column(column)
    for prompt_set in prompt_sets:
        rows = by_set.get(prompt_set, [])
        n = len(rows)
        resolved = sum(1 for r in rows if r["resolved"])
        diag_ok = sum(1 for r in rows if r["diagnosis_correct"])
        total_llm_calls = sum(r["llm_calls"] for r in rows) or 1
        malformed = sum(r["repairs"] for r in rows)  # a repair implies a malformed response
        tokens = sum(r["tokens_in"] + r["tokens_out"] for r in rows)
        wall = sum(r["wall_s"] for r in rows)
        table.add_row(
            prompt_set,
            f"{resolved}/{n}",
            f"{diag_ok / n:.1%}" if n else "-",
            f"{malformed / total_llm_calls:.3f}",
            str(tokens),
            f"{wall:.1f}",
            str(n),
        )
    console.print(table)

    first, second = prompt_sets[0], prompt_sets[1]
    by_sid_first = {r["scenario_id"]: r["resolved"] for r in by_set.get(first, [])}
    by_sid_second = {r["scenario_id"]: r["resolved"] for r in by_set.get(second, [])}
    common = sorted(set(by_sid_first) & set(by_sid_second))
    if common:
        p_value = mcnemar_exact_from_pairs(
            [by_sid_second[s] for s in common], [by_sid_first[s] for s in common]
        )
        console.print(
            f"McNemar exact p-value ({second} vs {first}, n={len(common)}): {p_value:.4f}"
        )
    console.print(f"run_set_id=[bold]{run_set_id}[/bold] ({len(records)} runs)")


@eval_app.command("ablation")
def eval_ablation(
    mechanisms: str = typer.Option(
        "retry,breaker,repair,fallback",
        "--mechanisms",
        help="comma-separated healing mechanisms to disable one at a time",
    ),
    faults: str = typer.Option("f30", "--faults", help="fault profile (healing stays on)"),
    scenarios: str = typer.Option(
        "all", "--scenarios", help="'all' for S01-S20, or a comma-separated list"
    ),
    repeats: int = typer.Option(1, "--repeats"),
    seed: int = typer.Option(42, "--seed"),
    llm_mode: str | None = typer.Option(
        None, "--llm-mode", help="live | oracle | mock (default: ROC_LLM_MODE)"
    ),
    workers: int = typer.Option(1, "--workers"),
    run_set: str | None = typer.Option(
        None, "--run-set", help="reuse/resume this run-set id (default: a fresh rs-ablation-<ts>)"
    ),
) -> None:
    """§9.13.5 #9: `faults`-on with healing on, one mechanism disabled per cell."""
    from roc.eval.matrix import MatrixOptions, ablation_cells, load_records, run_matrix
    from roc.knowledge.scenarios import load_all_scenarios

    mechanism_list = [m.strip() for m in mechanisms.split(",") if m.strip()]
    try:
        cells = ablation_cells(mechanism_list, faults=faults)  # type: ignore[arg-type]
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    known = sorted(load_all_scenarios())
    if scenarios == "all":
        scenario_ids = [s for s in known if s.startswith("S")]
    else:
        scenario_ids = [s.strip() for s in scenarios.split(",") if s.strip()]

    options = MatrixOptions(
        scenario_ids=scenario_ids,
        cells=cells,
        seed=seed,
        repeats=repeats,
        llm_mode=llm_mode,  # type: ignore[arg-type]
        workers=workers,
        kind="ablation",
    )
    console.print(
        f"running {faults}-on minus {mechanism_list} x {len(scenario_ids)} scenario(s)..."
    )
    run_set_id = run_matrix(options, run_set_id=run_set)
    records = load_records(run_set_id)

    table = Table(title=f"run_set_id={run_set_id}")
    for column in ("disabled mechanism", "resolved", "n"):
        table.add_column(column)
    by_cell: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        by_cell.setdefault(str(record["cell"]), []).append(record)
    for cell in [c.name for c in cells]:
        rows = by_cell.get(cell, [])
        resolved = sum(1 for r in rows if r["resolved"])
        table.add_row(cell, str(resolved), str(len(rows)))
    console.print(table)
    console.print(f"run_set_id=[bold]{run_set_id}[/bold] ({len(records)} runs)")


@eval_app.command("gate")
def eval_gate(
    run_set: str = typer.Option(..., "--run-set", help="matrix run-set id, or 'latest'"),
    oracle: bool = typer.Option(
        False, "--oracle", help="the CI profile (§9.13.4): higher headline bar, no FAILED runs"
    ),
    crash_junit: str = typer.Option(
        "var/reports/crash-junit.xml", "--crash-junit", help="`make test-crash`'s JUnit report"
    ),
) -> None:
    """§9.13.4's gate: pass/fail thresholds over a matrix run set. Exits 1 if any check fails."""
    from roc.eval.gate import evaluate_gate
    from roc.eval.matrix import load_records

    run_set_id = _resolve_run_set(run_set, kind="matrix", oracle=oracle)
    records = load_records(run_set_id)
    result = evaluate_gate(records, Path(crash_junit), oracle=oracle)

    title = f"Gate — run_set_id={run_set_id}" + (" (oracle profile)" if oracle else "")
    table = Table(title=title)
    for column in ("check", "result", "detail"):
        table.add_column(column)
    for check in result.checks:
        table.add_row(
            check.name, "[green]PASS[/green]" if check.passed else "[red]FAIL[/red]", check.detail
        )
    console.print(table)

    if not result.passed:
        console.print("[red]GATE FAILED[/red]")
        raise typer.Exit(code=1)
    console.print("[green]GATE PASSED[/green]")


# --------------------------------------------------------------------------- API / console (P10)


@app.command("serve")
def serve_cmd(
    host: str = typer.Option("127.0.0.1", "--host", help="bind address (local only — §9.14.2)"),
    port: int = typer.Option(8000, "--port"),
) -> None:
    """Serve the API (and, once P10.2+ builds it, the console) — local only."""
    import uvicorn

    from roc.api.app import create_app
    from roc.api.auth import AuthNotConfigured, auth_mode, require_auth_for_bind
    from roc.settings import redacted_database_url

    settings = get_settings()
    try:
        require_auth_for_bind(host, settings)
    except AuthNotConfigured as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from exc

    console.print(
        f"serving on http://{host}:{port} (var dir: {settings.var_dir}, "
        f"auth: {auth_mode(settings)}, store: {redacted_database_url(settings.database_url)})"
    )
    uvicorn.run(create_app(), host=host, port=port, log_level="info")
