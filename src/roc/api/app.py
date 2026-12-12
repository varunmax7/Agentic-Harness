"""The Ops Console's FastAPI app (§P10.1/§9.14.2). Local only: `roc serve` binds `127.0.0.1`.

Startup runs the recovery sweep (resume every run left neither terminal nor awaiting approval,
e.g. by a server crash or restart) before the app starts serving; shutdown drains the worker's
`ThreadPoolExecutor` so an in-flight run finishes its current step before the process exits.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from roc.api import service
from roc.api.auth import auth_mode
from roc.api.routers import admin, approvals, misc, runs
from roc.api.routers import eval as eval_router
from roc.api.worker import RunWorker
from roc.logging import get_logger
from roc.settings import get_settings

logger = get_logger(__name__)

#: `console/dist` (§P10.5's `npm run build` output), relative to the repo root — same layout
#: whether `roc serve` runs from a dev checkout or an installed package, since the console is
#: never published to PyPI as package data, only built alongside it.
CONSOLE_DIST = Path(__file__).resolve().parents[3] / "console" / "dist"


def create_app(*, var_dir: Path | None = None) -> FastAPI:
    settings = get_settings()
    base_var_dir = var_dir or settings.var_dir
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

    # Same-origin when `roc serve` serves the console itself; the hosted split puts the
    # console on its own domain (ADR 0009), so those origins are named explicitly rather
    # than with a wildcard — `*` would let any page a signed-in approver visits call this
    # API with their bearer token.
    origins = [o.strip() for o in (settings.cors_origins or "").split(",") if o.strip()]
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "Last-Event-ID"],
        )
    logger.info(
        "api: auth=%s, cors_origins=%s", auth_mode(settings), origins or "(same-origin only)"
    )

    app.include_router(misc.router, prefix="/api")
    app.include_router(runs.router, prefix="/api")
    app.include_router(approvals.router, prefix="/api")
    app.include_router(eval_router.router, prefix="/api")
    app.include_router(admin.router, prefix="/api")

    if CONSOLE_DIST.exists():
        app.mount("/assets", StaticFiles(directory=CONSOLE_DIST / "assets"), name="console-assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_console(full_path: str) -> FileResponse:
            """Everything not matched above (§P10.5): a real file in `dist/` (favicon, source
            maps) if one exists at that path, otherwise `index.html` so client-side routes
            (`/incidents/<id>`, a hard refresh included) resolve to the SPA, which then reads
            the path itself via `react-router`."""
            candidate = CONSOLE_DIST / full_path
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(CONSOLE_DIST / "index.html")

    return app
