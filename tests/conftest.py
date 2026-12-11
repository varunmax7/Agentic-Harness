"""Suite-wide defaults.

`ROC_EMBEDDINGS=hash` for every test, because the alternative (Chroma's ONNX MiniLM) downloads
a model on first use — a network call, which unit tests must never make, and a 90 MB cache
CI would pay for on every cold run. The hashing embedding is deterministic and offline, so
memory behaviour is testable; the two tests that are specifically about the real embedding set
`onnx` themselves and are marked `slow`.

Tracing is reset to `off` after every test: `roc.harness.telemetry` keeps the tracer provider
in module globals (the documented exception to "no global mutable state"), so a test that
turns on jsonl tracing into its own `tmp_path` would otherwise leave later tests writing spans
into a torn-down directory.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _offline_embeddings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ROC_EMBEDDINGS", "hash")


@pytest.fixture(autouse=True)
def _tracing_off_after_each_test(tmp_path: Path) -> Iterator[None]:
    yield
    from roc.harness import telemetry
    from roc.settings import RocSettings

    telemetry.init_tracing(RocSettings(var_dir=tmp_path, tracing="off"))
