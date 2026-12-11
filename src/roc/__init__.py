"""Resilient Ops Copilot (ROC)."""

from importlib.metadata import PackageNotFoundError, version

try:
    # One source of truth: pyproject.toml's `version`, read from the installed metadata.
    # Hardcoding it here is how `roc version` came to print 0.1.0 for the 1.0.0 release.
    __version__ = version("resilient-ops-copilot")
except PackageNotFoundError:  # pragma: no cover - a source tree with nothing installed
    __version__ = "unknown"
