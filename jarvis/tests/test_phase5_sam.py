"""
Phase 5 (Master Prompt §4.1) - SAM half of screen understanding
(UI element selection from screenshots).

Mirrors test_phase5_vlm.py / test_phase4_stt.py's structure exactly, since
SAMRouter is the same hybrid-switch pattern applied to segmentation instead
of description/transcription.
"""
import httpx
import pytest

from jarvis.vision.sam.base import Region
from jarvis.vision.sam.cloud_provider import CloudSAMProvider
from jarvis.vision.sam.local_provider import LocalSAMProvider
from jarvis.vision.router.sam_router import (
    SAMProviderNotFoundError,
    SAMRouter,
    SAMUnavailableAllTiersError,
)


class FakeSAMTransport:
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


def _ok_response(regions: list[dict] | None = None) -> httpx.Response:
    if regions is None:
        regions = [{"bbox": [10, 10, 100, 40], "score": 0.97, "label": "login_button"}]
    return httpx.Response(200, json={"regions": regions}, request=httpx.Request("POST", "https://x"))


def _make_router(cloud_transport, local_backend=None) -> SAMRouter:
    router = SAMRouter(max_attempts=2)
    cloud = CloudSAMProvider(name="sam-cloud-main", api_key="real-key", api_url="https://x/sam", transport=cloud_transport)
    local = LocalSAMProvider(name="local-sam-default", backend=local_backend)
    router.register(cloud, is_default=True)
    router.register(local, is_default=True)
    return router


# ---------------------------------------------------------------------------
# Automatic mode: cloud-preferred, local-fallback (§4.2 pattern applied to SAM)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_automatic_uses_cloud_when_healthy():
    router = _make_router(FakeSAMTransport(_ok_response()))
    result = await router.segment(b"fake-image-bytes")
    assert result.tier == "cloud"
    assert result.degraded is False
    assert len(result.regions) == 1
    assert result.regions[0].label == "login_button"


@pytest.mark.asyncio
async def test_automatic_falls_back_to_local_when_network_down():
    """Phase 5 SAM-half Definition of Done: killing network mid-session
    demonstrably falls back to local segmentation rather than hanging or
    silently failing."""
    transport = FakeSAMTransport(raise_exc=httpx.ConnectError("network unreachable"))
    router = _make_router(transport)

    result = await router.segment(b"fake-image-bytes")

    assert result.tier == "local"
    assert result.degraded is True
    assert len(result.regions) >= 1  # never an empty list on fallback


@pytest.mark.asyncio
async def test_automatic_fallback_repeats_across_multiple_calls_without_hanging():
    transport = FakeSAMTransport(raise_exc=httpx.ConnectError("still down"))
    router = _make_router(transport)

    for _ in range(3):
        result = await router.segment(b"image")
        assert result.tier == "local"
        assert result.degraded is True


@pytest.mark.asyncio
async def test_automatic_raises_if_no_local_fallback_registered():
    router = SAMRouter(max_attempts=1)
    cloud = CloudSAMProvider(
        name="cloud-only", api_key="real-key", api_url="https://x/sam",
        transport=FakeSAMTransport(raise_exc=httpx.ConnectError("down")),
    )
    router.register(cloud, is_default=True)

    with pytest.raises(SAMUnavailableAllTiersError):
        await router.segment(b"image")


# ---------------------------------------------------------------------------
# Explicit mode: caller intent is respected, not overridden
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_explicit_provider_selection_uses_exactly_that_provider():
    router = _make_router(FakeSAMTransport(_ok_response()))
    result = await router.segment(b"image", provider="sam-cloud-main")
    assert result.provider_name == "sam-cloud-main"
    assert result.tier == "cloud"


@pytest.mark.asyncio
async def test_explicit_local_provider_selection_bypasses_cloud_entirely():
    transport = FakeSAMTransport(_ok_response())
    router = _make_router(transport)

    result = await router.segment(b"image", provider="local-sam-default")

    assert result.provider_name == "local-sam-default"
    assert result.tier == "local"
    assert transport.calls == 0  # cloud was never touched


@pytest.mark.asyncio
async def test_explicit_unknown_provider_name_raises_model_not_found():
    router = _make_router(FakeSAMTransport(_ok_response()))
    with pytest.raises(SAMProviderNotFoundError):
        await router.segment(b"image", provider="nonexistent-sam")


@pytest.mark.asyncio
async def test_explicit_failing_provider_raises_rather_than_silently_swapping_to_local():
    transport = FakeSAMTransport(raise_exc=httpx.ConnectError("down"))
    router = _make_router(transport)

    with pytest.raises(SAMUnavailableAllTiersError):
        await router.segment(b"image", provider="sam-cloud-main")

    assert transport.calls >= 1  # cloud was genuinely attempted, not skipped


@pytest.mark.asyncio
async def test_list_providers_reports_registered_providers_and_health():
    router = _make_router(FakeSAMTransport(_ok_response()))
    statuses = {s.name: s for s in router.list_providers()}

    assert "sam-cloud-main" in statuses
    assert "local-sam-default" in statuses
    assert statuses["sam-cloud-main"].tier == "cloud"
    assert statuses["local-sam-default"].tier == "local"
    assert statuses["sam-cloud-main"].healthy is True


@pytest.mark.asyncio
async def test_list_providers_reflects_open_circuit_after_repeated_explicit_failures():
    transport = FakeSAMTransport(raise_exc=httpx.ConnectError("down"))
    router = _make_router(transport)

    for _ in range(3):
        with pytest.raises(SAMUnavailableAllTiersError):
            await router.segment(b"image", provider="sam-cloud-main")

    statuses = {s.name: s for s in router.list_providers()}
    assert statuses["sam-cloud-main"].healthy is False


# ---------------------------------------------------------------------------
# Cloud provider in isolation - real API failure modes never look empty (§0.2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cloud_provider_raises_auth_error_when_key_missing():
    provider = CloudSAMProvider(
        name="no-key", api_key=None, api_url="https://x/sam", transport=FakeSAMTransport(_ok_response())
    )
    from jarvis.vision.sam.cloud_provider import SAMAuthError

    with pytest.raises(SAMAuthError):
        await provider.segment(b"image")


@pytest.mark.asyncio
async def test_cloud_provider_raises_on_bad_credentials_http_status():
    bad_response = httpx.Response(401, json={"error": "bad key"}, request=httpx.Request("POST", "https://x"))
    provider = CloudSAMProvider(
        name="bad-key", api_key="wrong", api_url="https://x/sam", transport=FakeSAMTransport(bad_response)
    )
    from jarvis.vision.sam.cloud_provider import SAMAuthError

    with pytest.raises(SAMAuthError):
        await provider.segment(b"image")


@pytest.mark.asyncio
async def test_cloud_provider_raises_on_malformed_response_shape():
    malformed = httpx.Response(200, json={"unexpected": "shape"}, request=httpx.Request("POST", "https://x"))
    provider = CloudSAMProvider(
        name="malformed", api_key="real-key", api_url="https://x/sam", transport=FakeSAMTransport(malformed)
    )
    from jarvis.vision.sam.cloud_provider import SAMUnavailableError

    with pytest.raises(SAMUnavailableError):
        await provider.segment(b"image")


@pytest.mark.asyncio
async def test_cloud_provider_accepts_genuinely_empty_regions_as_a_valid_result():
    """Unlike VLM's empty-text case, an empty region list from a real 200
    is a legitimate answer (nothing segmentable), not a failure (§0.2 - the
    distinction is a real response was received and parsed correctly)."""
    empty = _ok_response(regions=[])
    provider = CloudSAMProvider(name="empty-ok", api_key="real-key", api_url="https://x/sam", transport=FakeSAMTransport(empty))

    result = await provider.segment(b"image")

    assert result.regions == []
    assert result.tier == "cloud"


@pytest.mark.asyncio
async def test_cloud_provider_parses_region_fields_correctly():
    response = _ok_response(regions=[{"bbox": [1, 2, 3, 4], "score": 0.5, "label": "icon"}])
    provider = CloudSAMProvider(name="ok", api_key="real-key", api_url="https://x/sam", transport=FakeSAMTransport(response))

    result = await provider.segment(b"image")

    assert result.regions == [Region(bbox=(1, 2, 3, 4), score=0.5, label="icon")]


# ---------------------------------------------------------------------------
# Local provider in isolation - always callable, zero network dependency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_local_provider_never_touches_network_and_always_returns_a_result():
    provider = LocalSAMProvider()
    result = await provider.segment(b"some image bytes")
    assert result.tier == "local"
    assert len(result.regions) >= 1  # never empty
