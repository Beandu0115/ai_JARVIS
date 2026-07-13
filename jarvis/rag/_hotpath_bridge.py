"""
Optional bridge to `rust/hotpath`'s compiled `bm25_score` (Master Prompt
§0.8, §13 Phase 10).

Per §0.8, this crate stayed inert until profiling `BM25Index.search()` at
realistic RAG scale showed a real, algorithm-irreducible-in-Python cost
even after the Python-level fix (cached term counts + postings - see
`sparse_retriever.py`'s `search()` docstring for the numbers). The native
extension is *never* a hard dependency, the same hybrid-switch shape as
every cloud/local model class elsewhere in this codebase: if it isn't
built (no Rust toolchain, CI hasn't produced the wheel yet, etc.),
`NATIVE_AVAILABLE` is False and callers keep using the pure-Python scoring
loop that already exists and is already covered by tests - this module
must never be required for the test suite to pass.
"""
from __future__ import annotations

import logging
from typing import cast

logger = logging.getLogger("jarvis.rag.hotpath_bridge")

try:
    from jarvis_hotpath import bm25_score as _native_bm25_score

    NATIVE_AVAILABLE = True
    logger.info("jarvis_hotpath native extension loaded - using compiled BM25 scorer")
except ImportError:
    _native_bm25_score = None
    NATIVE_AVAILABLE = False
    logger.info(
        "jarvis_hotpath native extension not built - falling back to pure-Python "
        "BM25 scorer (see rust/hotpath's build instructions; this is a supported, "
        "fully-functional degraded mode, not an error)"
    )


def bm25_score_native(
    query_terms: list[str],
    candidates: list[tuple[str, dict[str, int], int]],
    df: dict[str, int],
    n_docs: int,
    avg_len: float,
    k1: float,
    b: float,
    top_k: int,
) -> list[tuple[str, float]] | None:
    """Returns scored+ranked (doc_id, score) pairs via the native
    extension, or None if it isn't available - callers must fall back to
    the pure-Python path on None, never treat None as "zero results"
    (§0.2: unavailable is not the same thing as empty)."""
    if not NATIVE_AVAILABLE:
        return None
    return cast(
        "list[tuple[str, float]] | None",
        _native_bm25_score(query_terms, candidates, df, n_docs, avg_len, k1, b, top_k),
    )
