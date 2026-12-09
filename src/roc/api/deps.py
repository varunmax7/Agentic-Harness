"""FastAPI dependency wiring: every route reaches the worker/var_dir through `app.state`,
set once in `create_app()`, rather than re-reading `RocSettings` per request."""

from pathlib import Path

from fastapi import Request

from roc.api.worker import RunWorker


def get_worker(request: Request) -> RunWorker:
    worker: RunWorker = request.app.state.worker
    return worker


def get_var_dir(request: Request) -> Path:
    var_dir: Path = request.app.state.var_dir
    return var_dir
