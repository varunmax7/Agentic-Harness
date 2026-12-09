"""The API's background worker (§9.14.2): a 2-worker `ThreadPoolExecutor` that owns every
call into the `Runner` (which drives the graph synchronously, so it must never run on the
request thread). Route handlers build the (fast, I/O-light) `RunConfig` themselves and return
immediately; this just carries the (slow, LLM/tool-bound) drive to a terminal or paused state.
"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from roc.domain.run import RunConfig
from roc.graph.deps import build_deps
from roc.logging import get_logger
from roc.runtime.runner import NoSuchRun, Runner, decide_approval, resume_run

logger = get_logger(__name__)


class RunWorker:
    def __init__(self, *, var_dir: Path | None = None, max_workers: int = 2) -> None:
        self.var_dir = var_dir
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="roc-api")

    def start_run(self, run_cfg: RunConfig) -> None:
        self._executor.submit(self._start_run, run_cfg)

    def _start_run(self, run_cfg: RunConfig) -> None:
        deps = build_deps(run_cfg, var_dir=self.var_dir)
        try:
            Runner(deps).run()
        except Exception:
            logger.exception(
                "run %s failed outside the graph's own error handling", run_cfg.thread_id
            )
        finally:
            deps.close()

    def resume_thread(self, thread_id: str) -> None:
        self._executor.submit(self._resume_thread, thread_id)

    def _resume_thread(self, thread_id: str) -> None:
        try:
            resume_run(thread_id, var_dir=self.var_dir)
        except NoSuchRun:
            logger.warning("resume requested for unknown thread %s", thread_id)
        except Exception:
            logger.exception(
                "resume of %s failed outside the graph's own error handling", thread_id
            )

    def decide(
        self,
        approval_id: str,
        decision: Literal["approved", "rejected"],
        approver: str,
        comment: str | None,
    ) -> None:
        self._executor.submit(self._decide, approval_id, decision, approver, comment)

    def _decide(
        self,
        approval_id: str,
        decision: Literal["approved", "rejected"],
        approver: str,
        comment: str | None,
    ) -> None:
        try:
            decide_approval(
                approval_id, decision, approver=approver, comment=comment, var_dir=self.var_dir
            )
        except NoSuchRun:
            logger.warning("decision for unknown approval %s", approval_id)
        except Exception:
            logger.exception(
                "decide on %s failed outside the graph's own error handling", approval_id
            )

    def shutdown(self) -> None:
        self._executor.shutdown(wait=True)
