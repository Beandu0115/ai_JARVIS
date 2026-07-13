"""
`MLMEmbedderAdapter` (Master Prompt §4.1's MLM class "feeds RAG (§6)") -
the bridge between the async `MLMRouter` (this package) and RAGPipeline's
synchronous `Embedder` protocol (jarvis/rag/embeddings.py), which
`LocalVectorStore` calls directly and synchronously on every upsert/search.

Two problems this adapter solves, both real:

1. **Sync/async mismatch.** `Embedder.embed()` must be a plain synchronous
   call - `LocalVectorStore` was never designed to `await` anything, and
   changing that would ripple through Phase 3's RAG pipeline. Running the
   MLMRouter's async `embed()` from a sync method requires an event loop:
   `asyncio.run()` if nothing is already running, or - if this adapter is
   called from code that's already inside a running loop (e.g. an agent's
   async method calling `rag.query()` synchronously mid-coroutine) -
   `asyncio.run()` would raise `RuntimeError: cannot be called from a
   running event loop`. This adapter detects that case and instead runs
   the coroutine on a dedicated worker thread with its own fresh loop, so
   it never crashes and never silently returns a fake result either way.

2. **Never fail the whole pipeline.** Per §0.2 and matching
   `RAGPipeline.query()`'s own "vector store unavailable -> degrade to
   keyword-only, log a warning, never fail outright" behavior one layer
   up, a total MLM outage (cloud down *and* no local fallback registered,
   or a local-only router whose provider itself fails) degrades to an
   in-process `HashingEmbedder` rather than raising out of `embed()` -
   every degrade is logged loudly, never silent.

**Dimension note**: if the MLM router's cloud and local tiers produce
different vector dimensions (a real embedding API vs. the `dim`-256
`HashingEmbedder` fallback, or the fallback used here), mixed-dimension
vectors can end up in the same `LocalVectorStore` across calls. This is
intentionally left as-is rather than padded/truncated:
`embeddings.cosine_similarity` already treats a dimension mismatch as
similarity `0.0` rather than raising (see its own docstring-equivalent
guard clause) - so a dimension change degrades *specific comparisons* to
"no match", never a crash, which is the same fail-safe shape as everything
else in this pipeline.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import logging
from typing import Any, Coroutine, TypeVar

from jarvis.rag.embeddings import HashingEmbedder
from jarvis.rag.mlm.router import MLMRouter

logger = logging.getLogger("jarvis.rag.mlm.adapter")

_T = TypeVar("_T")


def _run_coroutine_blocking(coro: Coroutine[Any, Any, _T]) -> _T:
    """Runs `coro` to completion and returns its result, regardless of
    whether an event loop is already running on the calling thread."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        # No loop running on this thread - the common case (sync callers,
        # or a top-level script/test). Safe to just run it directly.
        return asyncio.run(coro)

    # A loop *is* already running on this thread (e.g. we're being called
    # synchronously from inside someone else's coroutine). asyncio.run()
    # would raise here, so hand the coroutine to a fresh loop on a
    # dedicated worker thread instead - this still blocks the calling
    # thread (a synchronous Protocol method has no other option), but it
    # never crashes and never deadlocks against the caller's own loop.
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


class MLMEmbedderAdapter:
    """
    Satisfies `jarvis.rag.embeddings.Embedder` (`.dim`, `.embed(text) ->
    list[float]`) so an `MLMRouter` can be dropped directly into
    `RAGPipeline(embedder=...)`.

    `dim` is fixed at construction to the given `fallback_dim` (matching
    the local `HashingEmbedder`'s default) rather than read dynamically
    off whichever provider last answered - `Embedder.dim` is a plain
    attribute the vector store reads without awaiting anything, so it
    can't reflect a value that depends on an async call.
    """

    def __init__(self, router: MLMRouter, fallback_dim: int = 256):
        self._router = router
        self._fallback = HashingEmbedder(dim=fallback_dim)
        self.dim = fallback_dim

    def embed(self, text: str) -> list[float]:
        try:
            result = _run_coroutine_blocking(self._router.embed(text))
            return result.vector
        except Exception as exc:  # noqa: BLE001 - any MLM-router failure degrades, never raises out of embed()
            logger.error(
                "mlm embedder adapter: MLM router unavailable (%s: %s) - "
                "degrading to local HashingEmbedder for this call",
                type(exc).__name__,
                exc,
            )
            return self._fallback.embed(text)
