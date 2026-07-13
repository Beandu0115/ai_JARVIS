"""
RAG & Embeddings (Master Prompt §6) - Phase 3's "basic RAG" slice.

Public surface: `RAGPipeline` is the one thing other code (Analysis Agent,
Phase 6+) should import. Everything else in this package is an internal
seam meant to be swapped later (real MLM embeddings in place of
`HashingEmbedder`, a real vector DB in place of `LocalVectorStore`)
without touching callers - the same pattern as `models/providers`.
"""
from __future__ import annotations

from jarvis.rag.chunker import Chunk, ChunkType, chunk_document
from jarvis.rag.embeddings import Embedder, HashingEmbedder
from jarvis.rag.pipeline import RAGPipeline
from jarvis.rag.sparse_retriever import BM25Index
from jarvis.rag.vector_store import LocalVectorStore, VectorStoreCorruptedError

__all__ = [
    "Chunk",
    "ChunkType",
    "chunk_document",
    "Embedder",
    "HashingEmbedder",
    "RAGPipeline",
    "BM25Index",
    "LocalVectorStore",
    "VectorStoreCorruptedError",
]
