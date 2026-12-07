"""Embedding functions for long-term memory (§9.9.1).

Two modes, chosen by ``ROC_EMBEDDINGS``:

* ``onnx`` (default) — Chroma's bundled ONNX all-MiniLM-L6-v2. Downloaded once to the user
  cache by ``roc doctor --warm-cache``; semantic, but needs the model on disk.
* ``hash`` — the deterministic 384-dim hashing embedding below. No model, no network, byte
  identical on every machine, which is what unit tests and CI need. Cosine similarity over
  it is token-overlap similarity, so it still ranks "the same words" first; it just has no
  notion of synonyms.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any, cast

from chromadb.api.types import Documents, EmbeddingFunction, Embeddings

HASH_DIM = 384
_TOKEN_RE = re.compile(r"[a-z0-9_]+")


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def hash_embed(text: str, *, dim: int = HASH_DIM) -> list[float]:
    """A signed hashing ("hashing trick") embedding, L2-normalised.

    Each token picks its own dimension and sign from its sha256, so the vector depends only
    on the token multiset — never on insertion order, dict iteration order or PYTHONHASHSEED.
    """
    vector = [0.0] * dim
    for token in _tokens(text):
        digest = hashlib.sha256(token.encode()).digest()
        index = int.from_bytes(digest[:4], "big") % dim
        sign = -1.0 if digest[4] & 1 else 1.0
        vector[index] += sign
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0.0:
        return vector
    return [value / norm for value in vector]


class HashEmbeddingFunction(EmbeddingFunction[Documents]):
    """`hash_embed` behind Chroma's embedding-function interface.

    ``name``/``get_config``/``build_from_config`` are what Chroma persists next to a
    collection so the same function is rebuilt when the collection is reopened; without them
    a persistent collection created with a custom function cannot be loaded back.
    """

    def __init__(self, dim: int = HASH_DIM) -> None:
        self.dim = dim

    def __call__(self, input: Documents) -> Embeddings:  # noqa: A002 - Chroma's parameter name
        return cast(Embeddings, [hash_embed(text, dim=self.dim) for text in input])

    @staticmethod
    def name() -> str:
        return "roc_hash"

    def get_config(self) -> dict[str, Any]:
        return {"dim": self.dim}

    @staticmethod
    def build_from_config(config: dict[str, Any]) -> HashEmbeddingFunction:
        return HashEmbeddingFunction(dim=int(config.get("dim", HASH_DIM)))


def build_embedding_function(mode: str) -> EmbeddingFunction[Documents] | None:
    """`None` means "let Chroma use its default" (the ONNX model)."""
    if mode == "hash":
        return HashEmbeddingFunction()
    return None
