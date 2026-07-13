"""
MLM (Masked LM) provider base types (Master Prompt §4.1, row 8).

"Embeddings, classification, NLP training - feeds RAG (§6), non-interactive."
Phase 3 already noted this class by name in `jarvis/rag/embeddings.py`
("Master Prompt §4.1's MLM class") but only ever shipped the local,
zero-dependency `HashingEmbedder` placeholder - there was no real
model-class seam (provider/router pair) the way VLM/SAM/LLM/SLM/LCM each
got. This module is that seam, "refining" the placeholder note into an
actual hybrid-switch model class, same pattern as everywhere else in
§4.1: a real cloud-backed provider, a real (if intentionally minimal)
local provider, and a router that picks between them.

Two capabilities, both async, both non-interactive (never user-facing
directly - always feeding RAG or another agent's classification need):

  - `embed(text)` -> a dense vector, for §6's dense retrieval.
  - `classify(text, labels)` -> a label + confidence, for the "classification"
    half of the table row (e.g. document/query tagging).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass
class EmbeddingResult:
    vector: list[float]
    dim: int
    provider_name: str
    tier: str  # "cloud" | "local"
    degraded: bool = False


@dataclass
class ClassificationResult:
    label: str
    score: float
    provider_name: str
    tier: str  # "cloud" | "local"
    degraded: bool = False


class MLMProvider(Protocol):
    name: str
    tier: str  # "cloud" | "local"

    async def embed(self, text: str, **kwargs: Any) -> EmbeddingResult: ...

    async def classify(self, text: str, labels: list[str], **kwargs: Any) -> ClassificationResult: ...
