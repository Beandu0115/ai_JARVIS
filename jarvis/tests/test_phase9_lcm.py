"""
Phase 9 (Master Prompt §4.1 row 9) - LCM (fast image generation) tests.

Mirrors test_phase5_sam.py / test_phase5_vlm.py's structure exactly, since
LCMRouter is the same hybrid-switch pattern applied to image generation
instead of segmentation/description.
"""
from __future__ import annotations

import base64

import httpx
import pytest

from jarvis.vision.lcm.cloud_provider import CloudLCMProvider, LCMAuthError, LCMUnavailableError
from jarvis.vision.lcm.local_provider import LocalLCMProvider
from jarvis.vision.router.lcm_router import (
    LCMProviderNotFoundError,
    LCMRouter,
    LCMUnavailableAllTiersError,
)

_REAL_PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="


class FakeLCMTransport:
    """Injectable transport - lets tests force specific failure modes without a real API call."""

    def __init__(self, response: httpx.Response | None = None, raise_exc: Exception | None = None):
        self._response = response
        self._raise_exc = raise_exc
        self.calls = 0

    async def post(self, url, *, headers, json):
        self.calls += 1
        if self._raise_exc:
            raise self._raise_exc
        return self._response


def _ok_response(image_b64: str | None = None) -> httpx.Response:
    if image_b64 is None:
        image_b64 = _REAL_PNG_B64
    return httpx.Response(200, json={"image_b64": image_b64}, request=httpx.Request("POST", "https://x"))


def _make_router(cloud_transport, local_backend=None) -> LCMRouter:
    router = LCMRouter(max_attempts=2)
    cloud = CloudLCMProvider(name="lcm-cloud-main", api_key="real-key", api_url="https://x/lcm", transport=cloud_transport)
    local = LocalLCMProvider(name="local-lcm-default", backend=local_backend)
    router.register(cloud, is_default=True)
    router.register(local, is_default=True)
    return router


# ---------------------------------------------------------------------------
# Automatic mode: cloud-preferred, local-fallback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_automatic_uses_cloud_when_healthy():
    router = _make_router(FakeLCMTransport(_ok_response()))
    result = await router.generate("a red bicycle")
    assert result.tier == "cloud"
    assert result.degraded is False
    assert result.image_bytes == base64.b64decode(_REAL_PNG_B64)


@pytest.mark.asyncio
async def test_automatic_falls_back_to_local_when_network_down():
    transport = FakeLCMTransport(raise_exc=httpx.ConnectError("network unreachable"))
    router = _make_router(transport)

    result = await router.generate("a red bicycle")

    assert result.tier == "local"
    assert result.degraded is True
    assert len(result.image_bytes) > 0  # never empty on fallback


@pytest.mark.asyncio
async def test_automatic_fallback_repeats_across_multiple_calls_without_hanging():
    transport = FakeLCMTransport(raise_exc=httpx.ConnectError("still down"))
    router = _make_router(transport)

    for _ in range(3):
        result = await router.generate("prompt")
        assert result.tier == "local"
        assert result.degraded is True


@pytest.mark.asyncio
async def test_automatic_raises_if_no_local_fallback_registered():
    router = LCMRouter(max_attempts=1)
    cloud = CloudLCMProvider(
        name="cloud-only", api_key="real-key", api_url="https://x/lcm",
        transport=FakeLCMTransport(raise_exc=httpx.ConnectError("down")),
    )
    router.register(cloud, is_default=True)

    with pytest.raises(LCMUnavailableAllTiersError):
        await router.generate("prompt")


# ---------------------------------------------------------------------------
# Explicit mode: caller intent is respected, not overridden
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_explicit_provider_selection_uses_exactly_that_provider():
    router = _make_router(FakeLCMTransport(_ok_response()))
    result = await router.generate("prompt", provider="lcm-cloud-main")
    assert result.provider_name == "lcm-cloud-main"
    assert result.tier == "cloud"


@pytest.mark.asyncio
async def test_explicit_local_provider_selection_bypasses_cloud_entirely():
    transport = FakeLCMTransport(_ok_response())
    router = _make_router(transport)

    result = await router.generate("prompt", provider="local-lcm-default")

    assert result.provider_name == "local-lcm-default"
    assert result.tier == "local"
    assert transport.calls == 0  # cloud was never touched


@pytest.mark.asyncio
async def test_explicit_unknown_provider_name_raises():
    router = _make_router(FakeLCMTransport(_ok_response()))
    with pytest.raises(LCMProviderNotFoundError):
        await router.generate("prompt", provider="nonexistent-lcm")


@pytest.mark.asyncio
async def test_explicit_failing_provider_raises_rather_than_silently_swapping_to_local():
    transport = FakeLCMTransport(raise_exc=httpx.ConnectError("down"))
    router = _make_router(transport)

    with pytest.raises(LCMUnavailableAllTiersError):
        await router.generate("prompt", provider="lcm-cloud-main")

    assert transport.calls >= 1  # cloud was genuinely attempted, not skipped


@pytest.mark.asyncio
async def test_list_providers_reports_registered_providers_and_health():
    router = _make_router(FakeLCMTransport(_ok_response()))
    statuses = {s.name: s for s in router.list_providers()}

    assert "lcm-cloud-main" in statuses
    assert "local-lcm-default" in statuses
    assert statuses["lcm-cloud-main"].tier == "cloud"
    assert statuses["local-lcm-default"].tier == "local"
    assert statuses["lcm-cloud-main"].healthy is True


# ---------------------------------------------------------------------------
# Cloud provider in isolation - real API failure modes never look empty (§0.2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cloud_provider_raises_auth_error_when_key_missing():
    provider = CloudLCMProvider(name="no-key", api_key=None, api_url="https://x/lcm", transport=FakeLCMTransport(_ok_response()))
    with pytest.raises(LCMAuthError):
        await provider.generate("prompt")


@pytest.mark.asyncio
async def test_cloud_provider_raises_on_bad_credentials_http_status():
    bad_response = httpx.Response(401, json={"error": "bad key"}, request=httpx.Request("POST", "https://x"))
    provider = CloudLCMProvider(name="bad-key", api_key="wrong", api_url="https://x/lcm", transport=FakeLCMTransport(bad_response))
    with pytest.raises(LCMAuthError):
        await provider.generate("prompt")


@pytest.mark.asyncio
async def test_cloud_provider_raises_on_malformed_response_shape():
    malformed = httpx.Response(200, json={"unexpected": "shape"}, request=httpx.Request("POST", "https://x"))
    provider = CloudLCMProvider(name="malformed", api_key="real-key", api_url="https://x/lcm", transport=FakeLCMTransport(malformed))
    with pytest.raises(LCMUnavailableError):
        await provider.generate("prompt")


@pytest.mark.asyncio
async def test_cloud_provider_raises_on_undecodable_base64():
    bad = httpx.Response(200, json={"image_b64": "not-valid-base64!!"}, request=httpx.Request("POST", "https://x"))
    provider = CloudLCMProvider(name="bad-b64", api_key="real-key", api_url="https://x/lcm", transport=FakeLCMTransport(bad))
    with pytest.raises(LCMUnavailableError):
        await provider.generate("prompt")


@pytest.mark.asyncio
async def test_cloud_provider_treats_empty_image_as_failure_not_success():
    """Unlike SAM's empty-regions case, an empty image is never a
    legitimate result (§0.2) - a real generation call always produces
    real bytes."""
    empty = _ok_response(image_b64="")
    provider = CloudLCMProvider(name="empty", api_key="real-key", api_url="https://x/lcm", transport=FakeLCMTransport(empty))
    with pytest.raises(LCMUnavailableError):
        await provider.generate("prompt")


@pytest.mark.asyncio
async def test_cloud_provider_returns_decoded_image_bytes_on_success():
    provider = CloudLCMProvider(name="ok", api_key="real-key", api_url="https://x/lcm", transport=FakeLCMTransport(_ok_response()))
    result = await provider.generate("a mountain at dawn")
    assert result.image_bytes == base64.b64decode(_REAL_PNG_B64)
    assert result.mime_type == "image/png"


# ---------------------------------------------------------------------------
# Local provider in isolation - always callable, zero network dependency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_local_provider_never_touches_network_and_always_returns_real_bytes():
    provider = LocalLCMProvider()
    result = await provider.generate("anything")
    assert result.tier == "local"
    assert len(result.image_bytes) > 0
    # A real, valid PNG - starts with the PNG magic bytes.
    assert result.image_bytes.startswith(b"\x89PNG\r\n\x1a\n")
