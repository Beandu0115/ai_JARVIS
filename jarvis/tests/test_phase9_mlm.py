"""
Phase 9 (Master Prompt §4.1 row 8) - MLM (embeddings + classification)
tests. Mirrors the other Phase 9/Phase 5 hybrid-switch test files, applied
to the two MLM operations (`embed`, `classify`).
"""
from __future__ import annotations

import httpx
import pytest

from jarvis.rag.mlm.cloud_provider import CloudMLMProvider, MLMAuthError, MLMUnavailableError
from jarvis.rag.mlm.local_provider import LocalMLMProvider
from jarvis.rag.mlm.router import (
    MLMProviderNotFoundError,
    MLMRouter,
    MLMUnavailableAllTiersError,
)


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


def _embed_ok(vector=None) -> httpx.Response:
    if vector is None:
        vector = [0.1, 0.2, 0.3]
    return httpx.Response(200, json={"embedding": vector}, request=httpx.Request("POST", "https://x"))


def _classify_ok(label="positive", score=0.9) -> httpx.Response:
    return httpx.Response(200, json={"label": label, "score": score}, request=httpx.Request("POST", "https://x"))


def _make_router(cloud_transport) -> MLMRouter:
    router = MLMRouter(max_attempts=2)
    cloud = CloudMLMProvider(name="mlm-cloud-main", api_key="real-key", api_url="https://x/mlm", transport=cloud_transport)
    local = LocalMLMProvider(name="local-mlm-default")
    router.register(cloud, is_default=True)
    router.register(local, is_default=True)
    return router


# ---------------------------------------------------------------------------
# embed() - automatic mode
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_embed_automatic_uses_cloud_when_healthy():
    router = _make_router(FakeMLMTransport(_embed_ok([0.1, 0.2, 0.3])))
    result = await router.embed("hello world")
    assert result.tier == "cloud"
    assert result.degraded is False
    assert result.vector == [0.1, 0.2, 0.3]
    assert result.dim == 3


@pytest.mark.asyncio
async def test_embed_automatic_falls_back_to_local_when_network_down():
    transport = FakeMLMTransport(raise_exc=httpx.ConnectError("network unreachable"))
    router = _make_router(transport)

    result = await router.embed("hello world")

    assert result.tier == "local"
    assert result.degraded is True
    assert len(result.vector) > 0


@pytest.mark.asyncio
async def test_embed_automatic_raises_if_no_local_fallback_registered():
    router = MLMRouter(max_attempts=1)
    cloud = CloudMLMProvider(
        name="cloud-only", api_key="real-key", api_url="https://x/mlm",
        transport=FakeMLMTransport(raise_exc=httpx.ConnectError("down")),
    )
    router.register(cloud, is_default=True)

    with pytest.raises(MLMUnavailableAllTiersError):
        await router.embed("hello")


# ---------------------------------------------------------------------------
# embed() - explicit mode
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_embed_explicit_local_provider_bypasses_cloud_entirely():
    transport = FakeMLMTransport(_embed_ok())
    router = _make_router(transport)

    result = await router.embed("hello", provider="local-mlm-default")

    assert result.tier == "local"
    assert transport.calls == 0


@pytest.mark.asyncio
async def test_embed_explicit_unknown_provider_raises():
    router = _make_router(FakeMLMTransport(_embed_ok()))
    with pytest.raises(MLMProviderNotFoundError):
        await router.embed("hello", provider="nonexistent")


@pytest.mark.asyncio
async def test_embed_explicit_failing_provider_raises_rather_than_silently_swapping():
    transport = FakeMLMTransport(raise_exc=httpx.ConnectError("down"))
    router = _make_router(transport)
    with pytest.raises(MLMUnavailableAllTiersError):
        await router.embed("hello", provider="mlm-cloud-main")
    assert transport.calls >= 1


# ---------------------------------------------------------------------------
# classify() - automatic + explicit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_classify_automatic_uses_cloud_when_healthy():
    router = _make_router(FakeMLMTransport(_classify_ok("positive", 0.9)))
    result = await router.classify("I love this", labels=["positive", "negative"])
    assert result.tier == "cloud"
    assert result.label == "positive"
    assert result.score == 0.9


@pytest.mark.asyncio
async def test_classify_automatic_falls_back_to_local_and_always_returns_a_candidate_label():
    transport = FakeMLMTransport(raise_exc=httpx.ConnectError("down"))
    router = _make_router(transport)

    result = await router.classify("totally unrelated text", labels=["sports", "finance"])

    assert result.tier == "local"
    assert result.degraded is True
    assert result.label in ("sports", "finance")  # never empty/None, even with zero overlap


@pytest.mark.asyncio
async def test_classify_local_provider_prefers_label_with_more_token_overlap():
    """The placeholder classifier is pure keyword overlap (see its own
    docstring) - it has no semantic understanding, so the test text must
    literally contain the winning label's word(s) to exercise a non-zero
    score deterministically."""
    provider = LocalMLMProvider()
    result = await provider.classify("let's plan some travel for next month", labels=["travel", "cooking"])
    assert result.label == "travel"
    assert result.score > 0


# ---------------------------------------------------------------------------
# Cloud provider in isolation - real API failure modes never look empty (§0.2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cloud_provider_embed_raises_auth_error_when_key_missing():
    provider = CloudMLMProvider(name="no-key", api_key=None, api_url="https://x/mlm", transport=FakeMLMTransport(_embed_ok()))
    with pytest.raises(MLMAuthError):
        await provider.embed("hi")


@pytest.mark.asyncio
async def test_cloud_provider_embed_raises_on_empty_vector():
    empty = _embed_ok(vector=[])
    provider = CloudMLMProvider(name="empty", api_key="real-key", api_url="https://x/mlm", transport=FakeMLMTransport(empty))
    with pytest.raises(MLMUnavailableError):
        await provider.embed("hi")


@pytest.mark.asyncio
async def test_cloud_provider_embed_raises_on_malformed_response():
    malformed = httpx.Response(200, json={"nope": True}, request=httpx.Request("POST", "https://x"))
    provider = CloudMLMProvider(name="malformed", api_key="real-key", api_url="https://x/mlm", transport=FakeMLMTransport(malformed))
    with pytest.raises(MLMUnavailableError):
        await provider.embed("hi")


@pytest.mark.asyncio
async def test_cloud_provider_classify_raises_on_bad_credentials():
    bad_response = httpx.Response(401, json={"error": "bad key"}, request=httpx.Request("POST", "https://x"))
    provider = CloudMLMProvider(name="bad-key", api_key="wrong", api_url="https://x/mlm", transport=FakeMLMTransport(bad_response))
    with pytest.raises(MLMAuthError):
        await provider.classify("hi", labels=["a", "b"])


@pytest.mark.asyncio
async def test_cloud_provider_classify_raises_if_label_outside_requested_set():
    """A classic §0.2 trap: an HTTP 200 whose payload doesn't actually
    answer the question asked (a label the caller never offered) must not
    be treated as success."""
    off_label = _classify_ok(label="not-a-requested-label", score=0.5)
    provider = CloudMLMProvider(name="off-label", api_key="real-key", api_url="https://x/mlm", transport=FakeMLMTransport(off_label))
    with pytest.raises(MLMUnavailableError):
        await provider.classify("hi", labels=["a", "b"])


@pytest.mark.asyncio
async def test_cloud_provider_classify_requires_at_least_one_label():
    provider = CloudMLMProvider(name="ok", api_key="real-key", api_url="https://x/mlm", transport=FakeMLMTransport(_classify_ok()))
    with pytest.raises(ValueError):
        await provider.classify("hi", labels=[])


# ---------------------------------------------------------------------------
# Local provider in isolation - always callable, zero network dependency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_local_provider_embed_is_deterministic_and_reuses_hashing_embedder():
    provider = LocalMLMProvider()
    r1 = await provider.embed("the quick brown fox")
    r2 = await provider.embed("the quick brown fox")
    assert r1.vector == r2.vector
    assert r1.dim == len(r1.vector)


@pytest.mark.asyncio
async def test_local_provider_classify_never_returns_empty_label_on_zero_overlap():
    provider = LocalMLMProvider()
    result = await provider.classify("zzz qqq xxx", labels=["alpha", "beta"])
    assert result.label in ("alpha", "beta")
    assert result.score == 0.0
