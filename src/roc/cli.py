import os
import shutil
import sys
from pathlib import Path

import httpx
import typer
from rich.console import Console
from rich.table import Table

from roc import __version__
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
def config_show() -> None:
    """Show the merged configuration (stub until P1)."""
    console.print("[yellow]roc config show is implemented in P1.[/yellow]")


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
    "audit",
    "memory",
    "eval",
    "serve",
):
    _stub_app(_name)
