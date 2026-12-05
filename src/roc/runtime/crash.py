"""Crash-point injection (implementation.md §9.8.6, P6.4).

`crash_point(name, thread_id, var_dir)` is a no-op unless `ROC_CRASH_AT` names this exact
point, in which case it creates a marker file so the *next* call for the same
`(thread_id, name)` is a no-op too — otherwise `roc resume` would crash again forever on the
very code path it is trying to get past. Telemetry is flushed before the hard exit so the
crash itself still shows up in the trace.
"""

import os
from pathlib import Path

from roc.harness import telemetry


def _marker_path(var_dir: Path, thread_id: str, name: str) -> Path:
    return var_dir / "crash" / f"{thread_id}.{name}"


def crash_point(name: str, *, thread_id: str, var_dir: Path) -> None:
    if os.environ.get("ROC_CRASH_AT") != name:
        return
    marker = _marker_path(var_dir, thread_id, name)
    if marker.exists():
        return  # already crashed here once for this thread; let the resume proceed
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(name, encoding="utf-8")
    telemetry.flush()
    os._exit(137)
