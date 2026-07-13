"""
Local MLM provider (Master Prompt §4.1) - the offline fallback tier.

`embed()` reuses Phase 3's `HashingEmbedder` directly rather than
duplicating hashing logic - it was already documented as "§4.1's MLM
class" placeholder (jarvis/rag/embeddings.py), so this is the same
deterministic, zero-dependency, zero-network vectorizer, just now sitting
behind the real `MLMProvider` seam instead of being reached for directly.

`classify()` is a new placeholder: deterministic keyword-overlap scoring
against the candidate labels. Like every other local/offline tier in this
codebase, it is intentionally minimal - NOT a real trained classifier -
and, like `LocalSAMProvider`'s "always at least one whole-image region"
guarantee, it always returns a real label from the candidates given, never
`None`/empty, even when overlap is zero (a genuine "best guess, low
confidence" answer is the correct offline degrade here, not a crash or an
empty result - §0.2).
"""
from __future__ import annotations

import re
from typing import Any, Protocol

from jarvis.rag.embeddings import HashingEmbedder
from jarvis.rag.mlm.base import ClassificationResult, EmbeddingResult

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text.lower()))


class LocalMLMBackend(Protocol):
    def embed_tokens(self, text: str) -> tuple[list[float], int]: ...

    def classify_tokens(self, text: str, labels: list[str]) -> tuple[str, float]: ...


class TemplateLocalMLMBackend:
    """Deterministic, zero-dependency placeholder backend."""

    def __init__(self, dim: int = 256):
        self._embedder = HashingEmbedder(dim=dim)

    def embed_tokens(self, text: str) -> tuple[list[float], int]:
        vector = self._embedder.embed(text)
        return vector, self._embedder.dim

    def classify_tokens(self, text: str, labels: list[str]) -> tuple[str, float]:
        text_tokens = _tokens(text)
        best_label = labels[0]
        best_score = 0.0
        for label in labels:
            label_tokens = _tokens(label)
            if not label_tokens:
                continue
            overlap = len(text_tokens & label_tokens) / len(label_tokens)
            if overlap > best_score:
                best_score = overlap
                best_label = label
        # Zero overlap with every label is a legitimate low-confidence
        # answer, not a failure - the first candidate label is returned
        # deterministically rather than picked arbitrarily.
        return best_label, best_score


class LocalMLMProvider:
    tier = "local"

    def __init__(self, name: str = "local-mlm-default", backend: LocalMLMBackend | None = None):
        self.name = name
        self._backend = backend or TemplateLocalMLMBackend()

    async def embed(self, text: str, **kwargs: Any) -> EmbeddingResult:
        vector, dim = self._backend.embed_tokens(text)
        return EmbeddingResult(vector=vector, dim=dim, provider_name=self.name, tier="local")

    async def classify(self, text: str, labels: list[str], **kwargs: Any) -> ClassificationResult:
        if not labels:
            raise ValueError("classify() requires at least one candidate label")
        label, score = self._backend.classify_tokens(text, labels)
        return ClassificationResult(label=label, score=score, provider_name=self.name, tier="local")
