"""
RAGPipeline (Master Prompt §6) - the single entry point for the rest of the
system (Analysis Agent in Phase 6+, RAG-backed search results, etc.).

Wires together every §6 requirement:
  - content-aware chunking (jarvis.rag.chunker)
  - hybrid retrieval: dense (LocalVectorStore) + sparse (BM25Index)
  - a reranking pass (reciprocal rank fusion) before results are returned
  - freshness/TTL (enforced by LocalVectorStore + this class's BM25 mirror)
  - fallback: if the vector store is unavailable, degrade to keyword-only
    search and log a warning - never fail outright, and never silently
    return an empty list when the sparse index does have results (§0.2).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from jarvis.rag.chunker import Chunk, chunk_document
from jarvis.rag.embeddings import Embedder, HashingEmbedder
from jarvis.rag.reranker import reciprocal_rank_fusion
from jarvis.rag.sparse_retriever import BM25Index
from jarvis.rag.vector_store import LocalVectorStore

logger = logging.getLogger("jarvis.rag.pipeline")


@dataclass
class RetrievedChunk:
    id: str
    text: str
    source: str
    score: float
    dense_available: bool


@dataclass
class RAGPipeline:
    embedder: Embedder = field(default_factory=HashingEmbedder)
    vector_store: LocalVectorStore = field(init=False)
    bm25: BM25Index = field(default_factory=BM25Index)
    # tracks per-chunk TTL so the BM25 mirror can also enforce freshness -
    # BM25Index itself has no notion of expiry, so the pipeline is
    # authoritative for that.
    _expirations: dict[str, float] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self.vector_store = LocalVectorStore(embedder=self.embedder)

    # -- ingestion -----------------------------------------------------

    def ingest_document(
        self, text: str, source: str, ttl_s: float | None = None
    ) -> list[Chunk]:
        """Chunk `text` (content-aware) and index every chunk into both the
        dense and sparse stores. Re-ingesting the same `source` replaces its
        prior chunks (freshness via versioning, §6/§12.1)."""
        self.vector_store.delete_by_source(source)
        self.bm25.delete_by_source(source)
        for chunk_id in [rid for rid in self._expirations if rid.startswith(f"{source}#")]:
            del self._expirations[chunk_id]

        chunks = chunk_document(text, source=source)
        now = time.time()
        for chunk in chunks:
            self.vector_store.upsert(
                record_id=chunk.id,
                text=chunk.content,
                source=chunk.source,
                chunk_type=chunk.chunk_type.value,
                ttl_s=ttl_s,
            )
            self.bm25.upsert(doc_id=chunk.id, text=chunk.content, source=chunk.source)
            if ttl_s is not None:
                self._expirations[chunk.id] = now + ttl_s

        logger.info("rag ingest source=%s chunks=%d ttl_s=%s", source, len(chunks), ttl_s)
        return chunks

    # -- retrieval -------------------------------------------------------

    def query(self, text: str, top_k: int = 5) -> list[RetrievedChunk]:
        """
        Hybrid retrieval + rerank. If the dense vector store is unavailable
        (raises), this degrades to sparse-only and logs a warning instead of
        raising - per §6's explicit fallback requirement. Expired chunks
        (TTL) are excluded from both paths.
        """
        now = time.time()
        live_bm25_ids = {
            doc_id
            for doc_id in list(self.bm25._docs)
            if self._expirations.get(doc_id, float("inf")) > now
        }

        sparse_results = [
            (doc_id, score)
            for doc_id, score in self.bm25.search(text, top_k=max(top_k * 3, top_k))
            if doc_id in live_bm25_ids
        ][:top_k]

        dense_available = True
        dense_results: list[tuple[str, float]] = []
        try:
            dense_results = [
                (rec.id, score)
                for rec, score in self.vector_store.search(text, top_k=max(top_k * 3, top_k))
            ][:top_k]
        except Exception as exc:  # noqa: BLE001 - any vector-store failure degrades, never hangs/raises
            dense_available = False
            logger.warning(
                "rag query: vector store unavailable (%s: %s) - degrading to keyword-only search",
                type(exc).__name__,
                exc,
            )

        if dense_available:
            fused = reciprocal_rank_fusion(dense_results, sparse_results)
        else:
            fused = sparse_results

        results: list[RetrievedChunk] = []
        for doc_id, score in fused[:top_k]:
            record_text = self.bm25.get_text(doc_id)
            source = self._source_of(doc_id)
            if record_text is None:
                continue
            results.append(
                RetrievedChunk(
                    id=doc_id, text=record_text, source=source, score=score,
                    dense_available=dense_available,
                )
            )

        logger.info(
            "rag query text=%r results=%d dense_available=%s", text[:80], len(results), dense_available
        )
        return results

    def _source_of(self, doc_id: str) -> str:
        doc = self.bm25._docs.get(doc_id)
        return doc.source if doc else doc_id.split("#", 1)[0]

    # -- redundancy: snapshot/restore delegate to the vector store --------

    def snapshot(self, path: str | Path) -> None:
        self.vector_store.snapshot(path)

    def restore(self, path: str | Path) -> None:
        self.vector_store = LocalVectorStore.load(path, embedder=self.embedder)
