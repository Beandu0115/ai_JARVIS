"""
Embeddings (Master Prompt §4.1's MLM class, feeding §6's dense retrieval).

`Embedder` is the seam. `HashingEmbedder` is a deterministic,
zero-dependency, zero-network placeholder - same pattern as
`LocalModelProvider`'s `TemplateLocalBackend` (§4.1 note): what matters for
Phase 3 is that dense retrieval has something real to run against today,
not a TODO. Swap in a real MLM-backed embedder (sentence-transformers,
an API embedding endpoint, etc.) later without touching the vector store
or retriever - they only depend on this Protocol.
"""
from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

_TOKEN_RE = re.compile(r"[a-z0-9]+")


class Embedder(Protocol):
    dim: int

    def embed(self, text: str) -> list[float]: ...


class HashingEmbedder:
    """
    Deterministic bag-of-words hashing vectorizer.

    Not a semantic embedding model - it has no notion of synonyms or word
    order. It exists so `LocalVectorStore`'s cosine-similarity search has a
    real, offline, dependency-free vector to search over from day one. This
    is exactly why the hybrid retriever (§6) never relies on dense search
    alone: sparse/BM25 covers what a hashing embedder structurally can't.
    """

    def __init__(self, dim: int = 256):
        self.dim = dim

    def _tokens(self, text: str) -> list[str]:
        return _TOKEN_RE.findall(text.lower())

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = self._tokens(text)
        for token in tokens:
            h = int(hashlib.blake2b(token.encode("utf-8"), digest_size=8).hexdigest(), 16)
            vec[h % self.dim] += 1.0

        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0:
            vec = [v / norm for v in vec]
        return vec


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)
