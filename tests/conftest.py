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
def _local_store_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never let a developer's `.env` point the test suite at a real database (ADR 0009).

    `connect()` deliberately ignores settings, but `open_harness_db()` reads them — and
    `build_deps` goes through it, so with `ROC_DATABASE_URL` set in `.env` the *unit* suite
    silently dials the hosted Postgres: every test that builds deps hung on a network round
    trip. An empty value beats the dotenv file (env vars outrank it in pydantic-settings) and
    reads as "no DSN", so every test is back on SQLite under its own `tmp_path`.

    Auth is pinned off for the same reason: a configured `ROC_SUPABASE_URL` would otherwise
    turn on token checks for tests that never set up a token. The tests that *do* exercise
    auth set these themselves, and their `monkeypatch.setenv` runs after this fixture.
    """
    monkeypatch.setenv("ROC_DATABASE_URL", "")
    monkeypatch.setenv("ROC_AUTH", "off")
    monkeypatch.setenv("ROC_SUPABASE_URL", "")


@pytest.fixture(autouse=True)
def _tracing_off_after_each_test(tmp_path: Path) -> Iterator[None]:
    yield
    from roc.harness import telemetry
    from roc.settings import RocSettings

    telemetry.init_tracing(RocSettings(var_dir=tmp_path, tracing="off"))
