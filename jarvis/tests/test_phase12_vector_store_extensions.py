"""
Phase 12 (Master Prompt §21) - unit tests for the two small additions
made to `jarvis.rag.vector_store.LocalVectorStore` to support
`MemoryStore.forget()`/`load()`: per-record `delete()` and a `records()`
accessor. Kept separate from `test_phase3_rag.py` so Phase 3's own test
file stays untouched (don't risk an already-green test file for an
unrelated addition).
"""
from __future__ import annotations

from jarvis.rag.embeddings import HashingEmbedder
from jarvis.rag.vector_store import LocalVectorStore


def test_delete_removes_record_and_returns_true():
    store = LocalVectorStore(embedder=HashingEmbedder())
    store.upsert("r1", "hello world", source="s1", chunk_type="fact")
    assert store.delete("r1") is True
    assert len(store) == 0


def test_delete_unknown_id_returns_false_never_raises():
    store = LocalVectorStore(embedder=HashingEmbedder())
    assert store.delete("does-not-exist") is False


def test_records_returns_everything_stored():
    store = LocalVectorStore(embedder=HashingEmbedder())
    store.upsert("r1", "one", source="s1", chunk_type="fact")
    store.upsert("r2", "two", source="s2", chunk_type="preference")
    ids = {r.id for r in store.records()}
    assert ids == {"r1", "r2"}
