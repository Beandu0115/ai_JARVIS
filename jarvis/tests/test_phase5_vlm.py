"""
Phase 5 (Master Prompt §4.1, §7-style pattern) - VLM half of screen
understanding.

Mirrors test_phase4_stt.py's structure exactly, since VLMRouter is the
same hybrid-switch pattern applied to image analysis instead of
transcription.
"""
import httpx
import pytest

from jarvis.vision.vlm.cloud_provider import CloudVLMProvider
from jarvis.vision.vlm.local_provider import LocalVLMProvider
from jarvis.vision.router.vlm_router import (
    VLMProviderNotFoundError,
    VLMRouter,
    VLMUnavailableAllTiersError,
)


class FakeVLMTransport:
    """Injectable transport - lets tests force specific failure modes without a real API call."""

    def __init__(self, response: httpx.Response | None = None, raise_exc: Exception | None = None):
        self._response = response
        self._raise_exc = raise_exc
        self.calls = 0

    async def post(self, url, *, headers, files, data):
        self.calls += 1
        if self._raise_exc:
            raise self._raise_exc
        return self._response


def _ok_response(text: str = "cloud description") -> httpx.Response:
    return httpx.Response(200, json={"text": text}, request=httpx.Request("POST", "https://x"))


def _make_router(cloud_transport, local_backend=None) -> VLMRouter:
    router = VLMRouter(max_attempts=2)
    cloud = CloudVLMProvider(name="vlm-cloud-main", api_key="real-key", api_url="https://x/vlm", transport=cloud_transport)
    local = LocalVLMProvider(name="local-vlm-default", backend=local_backend)
    router.register(cloud, is_default=True)
    router.register(local, is_default=True)
    return router


# ---------------------------------------------------------------------------
# Automatic mode: cloud-preferred, local-fallback (§4.2 pattern applied to VLM)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_automatic_uses_cloud_when_healthy():
    router = _make_router(FakeVLMTransport(_ok_response("a browser window with a login form")))
    result = await router.analyze(b"fake-image-bytes")
    assert result.tier == "cloud"
    assert result.degraded is False
    assert result.text == "a browser window with a login form"


@pytest.mark.asyncio
async def test_automatic_falls_back_to_local_when_network_down():
    """Phase 5 VLM-half Definition of Done: killing network mid-session
    demonstrably falls back to local analysis rather than hanging or
    silently failing."""
    transport = FakeVLMTransport(raise_exc=httpx.ConnectError("network unreachable"))
    router = _make_router(transport)

    result = await router.analyze(b"fake-image-bytes")

    assert result.tier == "local"
    assert result.degraded is True
    assert "local-fallback" in result.text


@pytest.mark.asyncio
async def test_automatic_fallback_repeats_across_multiple_calls_without_hanging():
    transport = FakeVLMTransport(raise_exc=httpx.ConnectError("still down"))
    router = _make_router(transport)

    for _ in range(3):
        result = await router.analyze(b"image")
        assert result.tier == "local"
        assert result.degraded is True


@pytest.mark.asyncio
async def test_automatic_raises_if_no_local_fallback_registered():
    router = VLMRouter(max_attempts=1)
    cloud = CloudVLMProvider(
        name="cloud-only", api_key="real-key", api_url="https://x/vlm",
        transport=FakeVLMTransport(raise_exc=httpx.ConnectError("down")),
    )
    router.register(cloud, is_default=True)

    with pytest.raises(VLMUnavailableAllTiersError):
        await router.analyze(b"image")


# ---------------------------------------------------------------------------
# Explicit mode: caller intent is respected, not overridden
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_explicit_provider_selection_uses_exactly_that_provider():
    router = _make_router(FakeVLMTransport(_ok_response("cloud reply")))
    result = await router.analyze(b"image", provider="vlm-cloud-main")
    assert result.provider_name == "vlm-cloud-main"
    assert result.tier == "cloud"


@pytest.mark.asyncio
async def test_explicit_local_provider_selection_bypasses_cloud_entirely():
    transport = FakeVLMTransport(_ok_response("should not be called"))
    router = _make_router(transport)

    result = await router.analyze(b"image", provider="local-vlm-default")

    assert result.provider_name == "local-vlm-default"
    assert result.tier == "local"
    assert transport.calls == 0  # cloud was never touched


@pytest.mark.asyncio
async def test_explicit_unknown_provider_name_raises_model_not_found():
    router = _make_router(FakeVLMTransport(_ok_response()))
    with pytest.raises(VLMProviderNotFoundError):
        await router.analyze(b"image", provider="nonexistent-vlm")


@pytest.mark.asyncio
async def test_explicit_failing_provider_raises_rather_than_silently_swapping_to_local():
    transport = FakeVLMTransport(raise_exc=httpx.ConnectError("down"))
    router = _make_router(transport)

    with pytest.raises(VLMUnavailableAllTiersError):
        await router.analyze(b"image", provider="vlm-cloud-main")

    assert transport.calls >= 1  # cloud was genuinely attempted, not skipped


@pytest.mark.asyncio
async def test_list_providers_reports_registered_providers_and_health():
    router = _make_router(FakeVLMTransport(_ok_response()))
    statuses = {s.name: s for s in router.list_providers()}

    assert "vlm-cloud-main" in statuses
    assert "local-vlm-default" in statuses
    assert statuses["vlm-cloud-main"].tier == "cloud"
    assert statuses["local-vlm-default"].tier == "local"
    assert statuses["vlm-cloud-main"].healthy is True


@pytest.mark.asyncio
async def test_list_providers_reflects_open_circuit_after_repeated_explicit_failures():
    transport = FakeVLMTransport(raise_exc=httpx.ConnectError("down"))
    router = _make_router(transport)

    for _ in range(3):
        with pytest.raises(VLMUnavailableAllTiersError):
            await router.analyze(b"image", provider="vlm-cloud-main")

    statuses = {s.name: s for s in router.list_providers()}
    assert statuses["vlm-cloud-main"].healthy is False


# ---------------------------------------------------------------------------
# Cloud provider in isolation - real API failure modes never look empty (§0.2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cloud_provider_raises_auth_error_when_key_missing():
    provider = CloudVLMProvider(
        name="no-key", api_key=None, api_url="https://x/vlm", transport=FakeVLMTransport(_ok_response())
    )
    from jarvis.vision.vlm.cloud_provider import VLMAuthError

    with pytest.raises(VLMAuthError):
        await provider.analyze(b"image")


@pytest.mark.asyncio
async def test_cloud_provider_raises_on_bad_credentials_http_status():
    bad_response = httpx.Response(401, json={"error": "bad key"}, request=httpx.Request("POST", "https://x"))
    provider = CloudVLMProvider(
        name="bad-key", api_key="wrong", api_url="https://x/vlm", transport=FakeVLMTransport(bad_response)
    )
    from jarvis.vision.vlm.cloud_provider import VLMAuthError

    with pytest.raises(VLMAuthError):
        await provider.analyze(b"image")


@pytest.mark.asyncio
async def test_cloud_provider_raises_on_malformed_response_shape():
    malformed = httpx.Response(200, json={"unexpected": "shape"}, request=httpx.Request("POST", "https://x"))
    provider = CloudVLMProvider(
        name="malformed", api_key="real-key", api_url="https://x/vlm", transport=FakeVLMTransport(malformed)
    )
    from jarvis.vision.vlm.cloud_provider import VLMUnavailableError

    with pytest.raises(VLMUnavailableError):
        await provider.analyze(b"image")


@pytest.mark.asyncio
async def test_cloud_provider_raises_on_empty_text_rather_than_returning_silently():
    """A 200 with an empty description must never look like a real success (§0.2)."""
    empty = httpx.Response(200, json={"text": ""}, request=httpx.Request("POST", "https://x"))
    provider = CloudVLMProvider(
        name="empty-text", api_key="real-key", api_url="https://x/vlm", transport=FakeVLMTransport(empty)
    )
    from jarvis.vision.vlm.cloud_provider import VLMUnavailableError

    with pytest.raises(VLMUnavailableError):
        await provider.analyze(b"image")


# ---------------------------------------------------------------------------
# Local provider in isolation - always callable, zero network dependency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_local_provider_never_touches_network_and_always_returns_a_result():
    provider = LocalVLMProvider()
    result = await provider.analyze(b"some image bytes", prompt="what is this?")
    assert result.tier == "local"
    assert result.text  # never empty
