"""
`MemoryStore` (Master Prompt §21, Phase 12) - durable, cross-session,
hybrid-retrieval memory: the feature Odysseus calls "the Brain" and
persistent memory. This is deliberately *not* a new persistence
subsystem. It is a thin, typed wrapper around two already-bulletproofed
Phase 3 building blocks:

  - `LocalVectorStore` (dense, semantic) - already has TTL/freshness,
    corruption-safe primary+rotating-backup snapshotting, and now (Phase
    12) per-record `delete()` and a `records()` accessor.
  - `BM25Index` (sparse, exact-token) - so a fact containing an exact
    name, id, or short keyword is still recallable even when the
    dense-only embedding would miss it (§8.1's rule applies to memory
    exactly as much as it applies to RAG).

Both are fused with the same Reciprocal Rank Fusion pass Phase 3 already
uses (`jarvis.rag.reranker.reciprocal_rank_fusion`) - no new fusion logic
to get subtly wrong.

**Single source of truth for persistence.** Rather than persisting the
dense and sparse indices separately (two files that could drift out of
sync after a crash between writes), only the `LocalVectorStore` snapshot
is ever written to disk. On `load()`, the BM25 mirror and the `kind`/
metadata records are rebuilt in memory from that one file - there is
structurally no way for the two indices to disagree after a restart,
because only one of them is ever the durable copy.

**`kind`** (e.g. `"fact"`, `"preference"`, `"episodic"`) is stored in
`VectorRecord.chunk_type` - a free-text field `LocalVectorStore` already
carries, reused rather than duplicated.
"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jarvis.memory.exceptions import MemoryRecordNotFoundError, MemoryStoreCorruptedError
from jarvis.rag.embeddings import Embedder, HashingEmbedder
from jarvis.rag.reranker import reciprocal_rank_fusion
from jarvis.rag.sparse_retriever import BM25Index
from jarvis.rag.vector_store import LocalVectorStore, VectorStoreCorruptedError

logger = logging.getLogger("jarvis.memory.store")


@dataclass
class MemoryRecord:
    """Public-facing view of a remembered fact - deliberately renames the
    RAG-layer's `chunk_type`/`ingested_at` to `kind`/`created_at` so agent
    code depends on memory-layer vocabulary, not RAG internals."""

    id: str
    text: str
    kind: str
    source: str
    created_at: float
    expires_at: float | None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class MemoryStore:
    embedder: Embedder = field(default_factory=HashingEmbedder)
    vector_store: LocalVectorStore = field(init=False)
    bm25: BM25Index = field(default_factory=BM25Index)

    def __post_init__(self) -> None:
        self.vector_store = LocalVectorStore(embedder=self.embedder)

    # -- write path ------------------------------------------------------

    def remember(
        self,
        text: str,
        *,
        kind: str = "fact",
        source: str = "user",
        ttl_s: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> MemoryRecord:
        """Persist one atomic fact/preference/episode. Unlike RAG's
        `ingest_document`, there is no chunking - a memory is already the
        unit of meaning the caller wants back verbatim."""
        record_id = uuid.uuid4().hex
        vec_record = self.vector_store.upsert(
            record_id=record_id,
            text=text,
            source=source,
            chunk_type=kind,
            ttl_s=ttl_s,
            metadata=metadata,
        )
        self.bm25.upsert(doc_id=record_id, text=text, source=source)
        logger.info("memory remember id=%s kind=%s source=%s", record_id, kind, source)
        return self._to_memory_record(vec_record)

    def forget(self, record_id: str) -> None:
        """Remove a fact from both indices. Raises `MemoryRecordNotFoundError`
        if it was never remembered (or already forgotten) - forgetting
        something that isn't there is a caller bug worth surfacing, not a
        silent no-op (§0.2)."""
        deleted = self.vector_store.delete(record_id)
        self.bm25.delete(record_id)
        if not deleted:
            raise MemoryRecordNotFoundError(record_id)
        logger.info("memory forget id=%s", record_id)

    # -- read path ---------------------------------------------------------

    def recall(
        self, query: str, *, kind: str | None = None, top_k: int = 5
    ) -> list[tuple[MemoryRecord, float]]:
        """Hybrid dense+sparse recall, fused by RRF, optionally filtered to
        one `kind`. An empty list here means "genuinely nothing relevant
        was ever remembered", which is a legitimate result per §0.2 - it is
        never returned because of an unhandled exception."""
        now = time.time()
        fetch_k = max(top_k * 3, top_k)

        sparse_results = self.bm25.search(query, top_k=fetch_k)

        dense_available = True
        dense_results: list[tuple[str, float]] = []
        try:
            dense_results = [
                (rec.id, score) for rec, score in self.vector_store.search(query, top_k=fetch_k)
            ]
        except Exception as exc:  # noqa: BLE001 - degrade, never hang/raise (§0.2, mirrors RAGPipeline)
            dense_available = False
            logger.warning(
                "memory recall: vector store unavailable (%s: %s) - degrading to keyword-only",
                type(exc).__name__,
                exc,
            )

        fused = (
            reciprocal_rank_fusion(dense_results, sparse_results)
            if dense_available
            else sparse_results
        )

        by_id = {r.id: r for r in self.vector_store.records()}
        results: list[tuple[MemoryRecord, float]] = []
        for record_id, score in fused:
            vec_record = by_id.get(record_id)
            if vec_record is None or vec_record.is_expired(now):
                continue
            if kind is not None and vec_record.chunk_type != kind:
                continue
            results.append((self._to_memory_record(vec_record), score))
            if len(results) >= top_k:
                break

        logger.info(
            "memory recall query=%r kind=%s results=%d dense_available=%s",
            query[:80],
            kind,
            len(results),
            dense_available,
        )
        return results

    def __len__(self) -> int:
        return len(self.vector_store)

    # -- persistence: delegates entirely to LocalVectorStore (see module
    # docstring for why there is deliberately only one durable copy) ------

    def snapshot(self, path: str | Path) -> None:
        self.vector_store.snapshot(path)

    @classmethod
    def load(cls, path: str | Path, embedder: Embedder | None = None) -> "MemoryStore":
        """Load from `path`. Corruption handling (primary -> backup ->
        raise) is entirely `LocalVectorStore`'s already-tested behavior;
        this just re-raises it as the memory-layer's own typed error so
        callers never need to import a RAG-layer exception."""
        embedder = embedder or HashingEmbedder()
        try:
            vector_store = LocalVectorStore.load(path, embedder=embedder)
        except VectorStoreCorruptedError as exc:
            raise MemoryStoreCorruptedError(str(exc)) from exc

        store = cls(embedder=embedder)
        store.vector_store = vector_store
        now = time.time()
        for rec in vector_store.records():
            if rec.is_expired(now):
                continue
            store.bm25.upsert(doc_id=rec.id, text=rec.text, source=rec.source)
        logger.info("memory store loaded path=%s records=%d", path, len(vector_store))
        return store

    @staticmethod
    def _to_memory_record(vec_record: Any) -> MemoryRecord:
        return MemoryRecord(
            id=vec_record.id,
            text=vec_record.text,
            kind=vec_record.chunk_type,
            source=vec_record.source,
            created_at=vec_record.ingested_at,
            expires_at=vec_record.expires_at,
            metadata=vec_record.metadata,
        )
