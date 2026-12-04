import json
import os
import shutil
import sys
from pathlib import Path

import httpx
import typer
from pydantic import BaseModel
from rich.console import Console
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
        console.print("[yellow]--warm-cache is a no-op until P7 (Chroma/ONNX wiring).[/yellow]")

    if any_fail:
        raise typer.Exit(code=1)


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


def _stub_app(name: str) -> typer.Typer:
    sub = typer.Typer(no_args_is_help=True, help=f"{name} commands (implemented in a later phase).")
    app.add_typer(sub, name=name)
    return sub


for _name in (
    "scenario",
    "world",
    "tools",
    "prompts",
    "llm",
    "run",
    "resume",
    "approvals",
    "memory",
    "eval",
    "serve",
):
    _stub_app(_name)


audit_app = typer.Typer(no_args_is_help=True, help="Inspect and verify the audit log.")
app.add_typer(audit_app, name="audit")


def _harness_db_path() -> Path:
    return get_settings().var_dir / "harness.db"


@audit_app.command("tail")
def audit_tail(
    thread: str | None = typer.Option(None, "--thread", help="Filter to one thread_id"),
    limit: int = typer.Option(50, "--limit", help="Max events to show"),
) -> None:
    """Print the most recent audit events, oldest first."""
    from roc.harness import audit as audit_mod
    from roc.harness.db import connect

    conn = connect(_harness_db_path())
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
    from roc.harness.db import connect
    from roc.harness.errors import AuditTampered

    conn = connect(_harness_db_path())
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
    from roc.harness.db import connect

    conn = connect(_harness_db_path())
    count = audit_mod.export(conn, Path(out), since=since)
    console.print(f"wrote {count} events to {out}")
