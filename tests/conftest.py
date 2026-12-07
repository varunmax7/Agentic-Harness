"""Suite-wide defaults.

`ROC_EMBEDDINGS=hash` for every test, because the alternative (Chroma's ONNX MiniLM) downloads
a model on first use — a network call, which unit tests must never make, and a 90 MB cache
CI would pay for on every cold run. The hashing embedding is deterministic and offline, so
memory behaviour is testable; the two tests that are specifically about the real embedding set
`onnx` themselves and are marked `slow`.
"""

import pytest


@pytest.fixture(autouse=True)
def _offline_embeddings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ROC_EMBEDDINGS", "hash")
