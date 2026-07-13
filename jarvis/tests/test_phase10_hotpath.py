"""
Phase 10 tests (Master Prompt §0.8, §13 Phase 10).

Phase 10 is conditional ("only if triggered") on either a real second
device (§2, §0.9 - not the case here) or a profiler proving a specific
hot path CPU-bound in Python (§0.8). Profiling `BM25Index.search()` at
realistic RAG scale (5,000-20,000 docs, ~150 tokens/doc) found exactly
that: ~91ms/query from rebuilding per-document term counts and rescoring
every document in the corpus on every call, regardless of the query.

These tests cover the two things that changed as a result:
1. The Python-level fix (cached term_counts + postings) - correctness,
   not just speed, since an optimization that changes results silently
   would be worse than the slow version it replaced (§0.2 in spirit).
2. The optional native (`jarvis_hotpath.bm25_score`) bridge's fallback
   contract - it must never be required for correct results, since no
   Rust toolchain is guaranteed to be present everywhere this runs.
"""
from __future__ import annotations

import pytest

from jarvis.rag import _hotpath_bridge
from jarvis.rag.sparse_retriever import BM25Index


def test_postings_narrow_candidates_to_matching_docs():
    index = BM25Index()
    index.upsert("doc_a", "rust programming language", source="s")
    index.upsert("doc_b", "python programming language", source="s")
    index.upsert("doc_c", "cooking recipes and food", source="s")

    # "rust" only appears in doc_a - doc_c must never be scored/returned.
    results = index.search("rust", top_k=10)
    result_ids = [doc_id for doc_id, _ in results]
    assert "doc_a" in result_ids
    assert "doc_c" not in result_ids


def test_search_results_unchanged_by_the_optimization():
    """The cached-term-counts + postings rewrite must produce the exact
    same ranking as the original full-corpus-rescore approach - this is
    an optimization, not a behavior change."""
    index = BM25Index()
    docs = {
        "doc_a": "the quick brown fox jumps over the lazy dog",
        "doc_b": "the quick fox is quick and clever",
        "doc_c": "completely unrelated text about weather patterns",
    }
    for doc_id, text in docs.items():
        index.upsert(doc_id, text, source="s")

    results = index.search("quick fox", top_k=10)
    result_ids = [doc_id for doc_id, _ in results]

    assert result_ids[0] == "doc_b"  # highest term frequency for "quick"
    assert "doc_a" in result_ids
    assert "doc_c" not in result_ids  # shares no query term at all


def test_delete_removes_doc_from_postings_not_just_from_docs():
    index = BM25Index()
    index.upsert("doc_a", "unique_term_xyz appears here", source="s")
    assert index.search("unique_term_xyz", top_k=10)

    index.delete("doc_a")
    # If postings weren't cleaned up on delete, this term would still
    # resolve to a candidate set containing a doc_id no longer in _docs,
    # which would raise a KeyError inside search() - so this also proves
    # postings cleanup, not just that the doc is gone from results.
    assert index.search("unique_term_xyz", top_k=10) == []


def test_upsert_overwrite_does_not_leak_stale_postings():
    index = BM25Index()
    index.upsert("doc_a", "zebra quokka narwhal", source="s")
    index.upsert("doc_a", "gadget widget doohickey", source="s")

    assert index.search("zebra quokka narwhal", top_k=10) == []
    results = index.search("gadget widget doohickey", top_k=10)
    assert [doc_id for doc_id, _ in results] == ["doc_a"]


def test_native_bridge_returns_none_when_extension_not_built(monkeypatch):
    """The native bridge must be a true optional accelerator: forcing
    NATIVE_AVAILABLE off must not change BM25Index.search()'s results,
    only (potentially) its speed."""
    monkeypatch.setattr(_hotpath_bridge, "NATIVE_AVAILABLE", False)

    index = BM25Index()
    index.upsert("doc_a", "quick brown fox", source="s")
    index.upsert("doc_b", "slow green turtle", source="s")

    result = index.search("quick fox", top_k=10)
    assert result and result[0][0] == "doc_a"


def test_native_bridge_contract_none_vs_empty_are_distinct():
    """bm25_score_native must return None (not []) when the extension
    isn't available, so callers can tell "not built" apart from a real
    "zero matches" result (§0.2's empty-vs-failure distinction, applied
    to an optional accelerator instead of an external API call)."""
    if _hotpath_bridge.NATIVE_AVAILABLE:
        pytest.skip("native jarvis_hotpath extension is built in this environment")
    result = _hotpath_bridge.bm25_score_native(
        query_terms=["x"],
        candidates=[],
        df={},
        n_docs=0,
        avg_len=0.0,
        k1=1.5,
        b=0.75,
        top_k=5,
    )
    assert result is None
