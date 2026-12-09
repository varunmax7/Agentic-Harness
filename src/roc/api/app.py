"""The Ops Console's FastAPI app (§P10.1/§9.14.2). Local only: `roc serve` binds `127.0.0.1`.

Startup runs the recovery sweep (resume every run left neither terminal nor awaiting approval,
e.g. by a server crash or restart) before the app starts serving; shutdown drains the worker's
`ThreadPoolExecutor` so an in-flight run finishes its current step before the process exits.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from roc.api import service
from roc.api.routers import admin, approvals, misc, runs
from roc.api.routers import eval as eval_router
from roc.api.worker import RunWorker
from roc.logging import get_logger
from roc.settings import get_settings

logger = get_logger(__name__)


def create_app(*, var_dir: Path | None = None) -> FastAPI:
    base_var_dir = var_dir or get_settings().var_dir
    worker = RunWorker(var_dir=base_var_dir)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        swept = service.recovery_sweep(worker, base_var_dir)
        if swept:
            logger.info("recovery sweep: resuming %d run(s): %s", len(swept), ", ".join(swept))
        try:
            yield
        finally:
            worker.shutdown()

    app = FastAPI(title="Resilient Ops Copilot", lifespan=lifespan)
    app.state.worker = worker
    app.state.var_dir = base_var_dir

    app.include_router(misc.router, prefix="/api")
    app.include_router(runs.router, prefix="/api")
    app.include_router(approvals.router, prefix="/api")
    app.include_router(eval_router.router, prefix="/api")
    app.include_router(admin.router, prefix="/api")

    return app
