"""
Phase 3 (Master Prompt §6) - "basic RAG" tests.

Covers: content-aware chunking, hybrid dense+sparse retrieval with a
reranking pass, freshness/TTL expiry, redundant vector-store
snapshot/backup recovery, and the fallback-to-keyword-search-on-vector-
store-failure path (§6's "never fail outright").
"""
from __future__ import annotations

import time

import pytest

from jarvis.rag.chunker import ChunkType, chunk_document
from jarvis.rag.pipeline import RAGPipeline
from jarvis.rag.reranker import reciprocal_rank_fusion
from jarvis.rag.sparse_retriever import BM25Index
from jarvis.rag.vector_store import LocalVectorStore, VectorStoreCorruptedError
from jarvis.rag.embeddings import HashingEmbedder


# ---------------------------------------------------------------------------
# Content-aware chunking
# ---------------------------------------------------------------------------


def test_chunker_splits_code_blocks_intact():
    text = (
        "Here is a function:\n\n"
        "```python\n"
        "def add(a, b):\n"
        "    return a + b\n"
        "```\n\n"
        "That's the whole thing."
    )
    chunks = chunk_document(text, source="doc1")
    types = [c.chunk_type for c in chunks]
    assert ChunkType.CODE in types
    code_chunk = next(c for c in chunks if c.chunk_type == ChunkType.CODE)
    assert "def add(a, b):" in code_chunk.content
    assert "return a + b" in code_chunk.content


def test_chunker_splits_tables_separately_from_prose():
    text = (
        "Some intro prose.\n\n"
        "| Name | Value |\n"
        "|------|-------|\n"
        "| a    | 1     |\n"
        "| b    | 2     |\n\n"
        "Some concluding prose."
    )
    chunks = chunk_document(text, source="doc2")
    types = [c.chunk_type for c in chunks]
    assert ChunkType.TABLE in types
    assert ChunkType.PROSE in types
    table_chunk = next(c for c in chunks if c.chunk_type == ChunkType.TABLE)
    assert "| a    | 1     |" in table_chunk.content


def test_chunker_sub_splits_long_prose_on_paragraph_boundaries():
    para = "word " * 50
    text = "\n\n".join([para] * 10)
    chunks = chunk_document(text, source="doc3", max_chars=300)
    assert len(chunks) > 1
    assert all(len(c.content) <= 300 or c.content.count(" ") < 10 for c in chunks)


def test_chunker_returns_empty_list_for_blank_document():
    assert chunk_document("   \n\n  ", source="empty") == []


# ---------------------------------------------------------------------------
# Reranking pass (reciprocal rank fusion)
# ---------------------------------------------------------------------------


def test_reciprocal_rank_fusion_favors_docs_ranked_well_in_both_lists():
    dense = [("a", 0.9), ("b", 0.8), ("c", 0.5)]
    sparse = [("b", 10.0), ("a", 1.0), ("c", 0.1)]
    fused = reciprocal_rank_fusion(dense, sparse)
    fused_ids = [doc_id for doc_id, _ in fused]
    # 'a' and 'b' each rank in the top two of both lists; 'c' is last in both.
    assert fused_ids[-1] == "c"
    assert set(fused_ids[:2]) == {"a", "b"}


def test_reciprocal_rank_fusion_handles_disjoint_rankings():
    fused = reciprocal_rank_fusion([("x", 1.0)], [("y", 1.0)])
    assert {doc_id for doc_id, _ in fused} == {"x", "y"}


# ---------------------------------------------------------------------------
# Hybrid retrieval end-to-end (RAGPipeline)
# ---------------------------------------------------------------------------


@pytest.fixture
def pipeline() -> RAGPipeline:
    return RAGPipeline(embedder=HashingEmbedder(dim=64))


def test_pipeline_retrieves_relevant_chunk_by_keyword(pipeline: RAGPipeline):
    pipeline.ingest_document(
        "The quokka is a small marsupial found on Rottnest Island.", source="animals"
    )
    pipeline.ingest_document(
        "Quarterly revenue grew twelve percent driven by cloud subscriptions.",
        source="finance",
    )

    results = pipeline.query("quokka marsupial", top_k=3)

    assert results
    assert any("quokka" in r.text.lower() for r in results)


def test_pipeline_reingesting_same_source_replaces_old_chunks(pipeline: RAGPipeline):
    pipeline.ingest_document("Version one of the policy document.", source="policy")
    pipeline.ingest_document("Version two of the policy document, fully revised.", source="policy")

    results = pipeline.query("policy document", top_k=5)
    texts = [r.text for r in results]
    assert not any("Version one" in t for t in texts)
    assert any("Version two" in t for t in texts)


def test_pipeline_excludes_expired_chunks(pipeline: RAGPipeline):
    pipeline.ingest_document("Ephemeral incident report about a server outage.", source="incident", ttl_s=0.01)
    time.sleep(0.05)

    results = pipeline.query("incident server outage", top_k=5)

    assert not any("incident" in r.text.lower() for r in results)


def test_pipeline_falls_back_to_keyword_search_when_vector_store_unavailable(pipeline: RAGPipeline, monkeypatch):
    pipeline.ingest_document(
        "The eventbus must never drop messages silently under load.", source="architecture"
    )

    def broken_search(*args, **kwargs):
        raise RuntimeError("simulated vector store outage")

    monkeypatch.setattr(pipeline.vector_store, "search", broken_search)

    results = pipeline.query("eventbus drop messages", top_k=3)

    # Never fails outright (§6) - keyword/BM25 path still finds the match.
    assert results
    assert all(r.dense_available is False for r in results)
    assert any("eventbus" in r.text.lower() for r in results)


def test_pipeline_query_never_raises_even_with_empty_index(pipeline: RAGPipeline):
    assert pipeline.query("anything at all") == []


# ---------------------------------------------------------------------------
# Redundant vector store: snapshot + backup recovery
# ---------------------------------------------------------------------------


def test_vector_store_snapshot_and_load_round_trip(tmp_path):
    embedder = HashingEmbedder(dim=32)
    store = LocalVectorStore(embedder=embedder)
    store.upsert("doc#0", text="hello world", source="doc", chunk_type="prose")

    path = tmp_path / "index.json"
    store.snapshot(path)

    restored = LocalVectorStore.load(path, embedder=embedder)
    assert len(restored) == 1
    results = restored.search("hello world", top_k=1)
    assert results and results[0][0].text == "hello world"


def test_vector_store_recovers_from_backup_when_primary_corrupted(tmp_path):
    embedder = HashingEmbedder(dim=32)
    store = LocalVectorStore(embedder=embedder)
    store.upsert("doc#0", text="first version", source="doc", chunk_type="prose")

    path = tmp_path / "index.json"
    store.snapshot(path)  # writes primary, no .bak yet (nothing to rotate)

    store.upsert("doc#1", text="second version", source="doc2", chunk_type="prose")
    store.snapshot(path)  # rotates first snapshot into .bak, writes new primary

    # Corrupt the primary only.
    path.write_text("{ not valid json", encoding="utf-8")

    restored = LocalVectorStore.load(path, embedder=embedder)
    # Recovered from backup (the first snapshot), not left empty or raising.
    assert len(restored) == 1


def test_vector_store_load_raises_typed_error_when_both_copies_corrupted(tmp_path):
    path = tmp_path / "index.json"
    path.write_text("not json at all", encoding="utf-8")

    with pytest.raises(VectorStoreCorruptedError):
        LocalVectorStore.load(path, embedder=HashingEmbedder())


def test_vector_store_load_raises_when_no_snapshot_exists_at_all(tmp_path):
    path = tmp_path / "missing.json"
    with pytest.raises(VectorStoreCorruptedError):
        LocalVectorStore.load(path, embedder=HashingEmbedder())


# ---------------------------------------------------------------------------
# Sparse index in isolation (the fallback path's foundation)
# ---------------------------------------------------------------------------


def test_bm25_index_search_and_delete_by_source():
    index = BM25Index()
    index.upsert("a#0", "the quick brown fox jumps over the lazy dog", source="a")
    index.upsert("b#0", "completely unrelated text about spreadsheets", source="b")

    results = index.search("quick fox")
    assert results and results[0][0] == "a#0"

    removed = index.delete_by_source("a")
    assert removed == 1
    assert index.search("quick fox") == []


def test_bm25_index_empty_query_and_empty_index_never_raise():
    index = BM25Index()
    assert index.search("anything") == []
    index.upsert("a#0", "some content", source="a")
    assert index.search("") == []
