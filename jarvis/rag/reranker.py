"""
Reranking pass (Master Prompt §6) - fuses the dense and sparse rankings
before anything reaches the main LLM's context, rather than just picking
whichever single retriever ran first.

Uses Reciprocal Rank Fusion (RRF): rank-based rather than score-based, so
it works even though dense (cosine similarity) and sparse (BM25) scores
are on completely different, incomparable scales.
"""
from __future__ import annotations


def reciprocal_rank_fusion(
    *rankings: list[tuple[str, float]], k: int = 60
) -> list[tuple[str, float]]:
    """
    `rankings` is one or more `[(doc_id, score), ...]` lists, each already
    sorted best-first. Returns a single fused `[(doc_id, fused_score), ...]`
    list, sorted best-first, deduplicated by doc_id.
    """
    fused: dict[str, float] = {}
    for ranking in rankings:
        for rank, (doc_id, _score) in enumerate(ranking, start=1):
            fused[doc_id] = fused.get(doc_id, 0.0) + 1.0 / (k + rank)

    return sorted(fused.items(), key=lambda pair: pair[1], reverse=True)
