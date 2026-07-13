"""
Phase 9 - `MLMEmbedderAdapter` (jarvis/rag/mlm/adapter.py), the bridge that
lets an `MLMRouter` serve as `RAGPipeline`'s synchronous `Embedder`.

Covers: normal sync use, use from inside an already-running event loop
(the case `asyncio.run()` alone can't handle), and the "MLM totally
unavailable -> degrade to HashingEmbedder, never raise" path (§0.2), each
verified both in isolation and wired into a real `RAGPipeline`.
"""
from __future__ import annotations

import httpx
import pytest

from jarvis.rag.mlm.adapter import MLMEmbedderAdapter
from jarvis.rag.mlm.cloud_provider import CloudMLMProvider
from jarvis.rag.mlm.local_provider import LocalMLMProvider
from jarvis.rag.mlm.router import MLMRouter
from jarvis.rag.pipeline import RAGPipeline


class FakeMLMTransport:
    def __init__(self, response: httpx.Response | None = None, raise_exc: Exception | None = None):
        self._response = response
        self._raise_exc = raise_exc
        self.calls = 0

    async def post(self, url, *, headers, json):
        self.calls += 1
        if self._raise_exc:
            raise self._raise_exc
        return self._response


def _embed_ok(vector):
    return httpx.Response(200, json={"embedding": vector}, request=httpx.Request("POST", "https://x"))


def test_adapter_embed_works_synchronously_with_no_running_loop():
    router = MLMRouter()
    router.register(LocalMLMProvider(), is_default=True)
    adapter = MLMEmbedderAdapter(router, fallback_dim=256)

    vector = adapter.embed("hello world")
    assert isinstance(vector, list)
    assert len(vector) == 256


def test_adapter_prefers_cloud_when_registered_and_healthy():
    router = MLMRouter()
    cloud = CloudMLMProvider(
        name="cloud", api_key="real-key", api_url="https://x/mlm",
        transport=FakeMLMTransport(_embed_ok([1.0, 0.0, 0.0])),
    )
    router.register(cloud, is_default=True)
    router.register(LocalMLMProvider(), is_default=True)
    adapter = MLMEmbedderAdapter(router)

    vector = adapter.embed("hello")
    assert vector == [1.0, 0.0, 0.0]


def test_adapter_degrades_to_local_hashing_embedder_when_mlm_totally_unavailable():
    """No local fallback registered on the router at all - the adapter's
    *own* fallback (a plain HashingEmbedder) must still produce a real
    vector rather than raising out of embed() (§0.2)."""
    router = MLMRouter(max_attempts=1)
    cloud = CloudMLMProvider(
        name="cloud-only", api_key="real-key", api_url="https://x/mlm",
        transport=FakeMLMTransport(raise_exc=httpx.ConnectError("down")),
    )
    router.register(cloud, is_default=True)
    adapter = MLMEmbedderAdapter(router, fallback_dim=64)

    vector = adapter.embed("hello world")  # must not raise
    assert len(vector) == 64
    assert any(v != 0.0 for v in vector)


@pytest.mark.asyncio
async def test_adapter_embed_works_when_called_from_inside_a_running_event_loop():
    """Exercises the thread-backed branch of _run_coroutine_blocking -
    calling adapter.embed() synchronously from within an async test
    function means a loop is already running on this thread."""
    router = MLMRouter()
    router.register(LocalMLMProvider(), is_default=True)
    adapter = MLMEmbedderAdapter(router)

    vector = adapter.embed("called from a coroutine")
    assert isinstance(vector, list)
    assert len(vector) == adapter.dim


# ---------------------------------------------------------------------------
# Wired into a real RAGPipeline
# ---------------------------------------------------------------------------


def test_rag_pipeline_ingest_and_query_work_with_mlm_adapter_as_embedder():
    router = MLMRouter()
    router.register(LocalMLMProvider(), is_default=True)
    pipeline = RAGPipeline(embedder=MLMEmbedderAdapter(router, fallback_dim=256))

    pipeline.ingest_document(
        "The quick brown fox jumps over the lazy dog.", source="doc1"
    )
    results = pipeline.query("quick brown fox")

    assert len(results) >= 1
    assert any("fox" in r.text for r in results)
