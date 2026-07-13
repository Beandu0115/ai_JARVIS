"""
Phase 4 (Master Prompt §7) - TTS half of the speech pipeline.

Mirrors test_phase4_stt.py's structure exactly, since TTSRouter is the
same hybrid-switch pattern applied to speech synthesis.
"""
import httpx
import pytest

from jarvis.speech.tts.cloud_provider import AzureEdgeTTSProvider
from jarvis.speech.tts.local_provider import LocalKokoroTTSProvider
from jarvis.speech.router.tts_router import (
    TTSModelNotFoundError,
    TTSRouter,
    TTSUnavailableAllTiersError,
)


class FakeTTSTransport:
    """Injectable transport - lets tests force specific failure modes without a real API call."""

    def __init__(self, response: httpx.Response | None = None, raise_exc: Exception | None = None):
        self._response = response
        self._raise_exc = raise_exc
        self.calls = 0

    async def post(self, url, *, headers, content):
        self.calls += 1
        if self._raise_exc:
            raise self._raise_exc
        return self._response


def _ok_response(audio: bytes = b"\xff\xfbfake-mp3-bytes") -> httpx.Response:
    return httpx.Response(200, content=audio, request=httpx.Request("POST", "https://x"))


def _make_router(cloud_transport, local_backend=None) -> TTSRouter:
    router = TTSRouter(max_attempts=2)
    cloud = AzureEdgeTTSProvider(name="edge-main", api_key="real-key", transport=cloud_transport)
    local = LocalKokoroTTSProvider(name="local-tts-default", backend=local_backend)
    router.register(cloud, is_default=True)
    router.register(local, is_default=True)
    return router


# ---------------------------------------------------------------------------
# Automatic mode: cloud-preferred, local-fallback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_automatic_uses_cloud_when_healthy():
    router = _make_router(FakeTTSTransport(_ok_response(b"real-audio-bytes")))
    result = await router.synthesize("hello there")
    assert result.tier == "cloud"
    assert result.degraded is False
    assert result.audio == b"real-audio-bytes"


@pytest.mark.asyncio
async def test_automatic_falls_back_to_local_when_network_down():
    """Phase 4 TTS-half Definition of Done: killing network mid-session
    demonstrably falls back to local synthesis rather than hanging or
    silently failing."""
    transport = FakeTTSTransport(raise_exc=httpx.ConnectError("network unreachable"))
    router = _make_router(transport)

    result = await router.synthesize("hello there")

    assert result.tier == "local"
    assert result.degraded is True
    assert result.audio  # real (if silent) audio bytes, never empty
    assert result.audio_format == "wav"


@pytest.mark.asyncio
async def test_automatic_fallback_repeats_across_multiple_calls_without_hanging():
    transport = FakeTTSTransport(raise_exc=httpx.ConnectError("still down"))
    router = _make_router(transport)

    for _ in range(3):
        result = await router.synthesize("hi again")
        assert result.tier == "local"
        assert result.degraded is True


@pytest.mark.asyncio
async def test_automatic_raises_if_no_local_fallback_registered():
    router = TTSRouter(max_attempts=1)
    cloud = AzureEdgeTTSProvider(
        name="cloud-only", api_key="real-key",
        transport=FakeTTSTransport(raise_exc=httpx.ConnectError("down")),
    )
    router.register(cloud, is_default=True)

    with pytest.raises(TTSUnavailableAllTiersError):
        await router.synthesize("hi")


# ---------------------------------------------------------------------------
# Explicit mode: caller intent is respected, not overridden
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_explicit_provider_selection_uses_exactly_that_provider():
    router = _make_router(FakeTTSTransport(_ok_response()))
    result = await router.synthesize("hi", provider="edge-main")
    assert result.provider_name == "edge-main"
    assert result.tier == "cloud"


@pytest.mark.asyncio
async def test_explicit_local_provider_selection_bypasses_cloud_entirely():
    transport = FakeTTSTransport(_ok_response())
    router = _make_router(transport)

    result = await router.synthesize("hi", provider="local-tts-default")

    assert result.provider_name == "local-tts-default"
    assert result.tier == "local"
    assert transport.calls == 0  # cloud was never touched


@pytest.mark.asyncio
async def test_explicit_unknown_provider_name_raises_model_not_found():
    router = _make_router(FakeTTSTransport(_ok_response()))
    with pytest.raises(TTSModelNotFoundError):
        await router.synthesize("hi", provider="nonexistent-tts")


@pytest.mark.asyncio
async def test_explicit_failing_provider_raises_rather_than_silently_swapping_to_local():
    transport = FakeTTSTransport(raise_exc=httpx.ConnectError("down"))
    router = _make_router(transport)

    with pytest.raises(TTSUnavailableAllTiersError):
        await router.synthesize("hi", provider="edge-main")

    assert transport.calls >= 1  # cloud was genuinely attempted, not skipped


@pytest.mark.asyncio
async def test_list_providers_reports_registered_providers_and_health():
    router = _make_router(FakeTTSTransport(_ok_response()))
    statuses = {s.name: s for s in router.list_providers()}

    assert "edge-main" in statuses
    assert "local-tts-default" in statuses
    assert statuses["edge-main"].tier == "cloud"
    assert statuses["local-tts-default"].tier == "local"
    assert statuses["edge-main"].healthy is True


@pytest.mark.asyncio
async def test_list_providers_reflects_open_circuit_after_repeated_explicit_failures():
    transport = FakeTTSTransport(raise_exc=httpx.ConnectError("down"))
    router = _make_router(transport)

    for _ in range(3):
        with pytest.raises(TTSUnavailableAllTiersError):
            await router.synthesize("hi", provider="edge-main")

    statuses = {s.name: s for s in router.list_providers()}
    assert statuses["edge-main"].healthy is False


# ---------------------------------------------------------------------------
# Cloud provider in isolation - real API failure modes never look like success (§0.2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cloud_provider_raises_auth_error_when_key_missing():
    provider = AzureEdgeTTSProvider(name="no-key", api_key=None, transport=FakeTTSTransport(_ok_response()))
    from jarvis.speech.tts.cloud_provider import TTSAuthError

    with pytest.raises(TTSAuthError):
        await provider.synthesize("hi")


@pytest.mark.asyncio
async def test_cloud_provider_raises_on_bad_credentials_http_status():
    bad_response = httpx.Response(401, content=b"", request=httpx.Request("POST", "https://x"))
    provider = AzureEdgeTTSProvider(name="bad-key", api_key="wrong", transport=FakeTTSTransport(bad_response))
    from jarvis.speech.tts.cloud_provider import TTSAuthError

    with pytest.raises(TTSAuthError):
        await provider.synthesize("hi")


@pytest.mark.asyncio
async def test_cloud_provider_raises_on_200_with_empty_audio_body():
    """A 200 with zero bytes is the silent-failure shape §0.2 exists to catch -
    it must never be treated as a successful (if silent) synthesis."""
    empty_response = httpx.Response(200, content=b"", request=httpx.Request("POST", "https://x"))
    provider = AzureEdgeTTSProvider(name="empty-body", api_key="real-key", transport=FakeTTSTransport(empty_response))
    from jarvis.speech.tts.cloud_provider import TTSUnavailableError

    with pytest.raises(TTSUnavailableError):
        await provider.synthesize("hi")


# ---------------------------------------------------------------------------
# Local provider in isolation - always callable, zero network dependency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_local_provider_never_touches_network_and_always_returns_real_audio():
    provider = LocalKokoroTTSProvider()
    result = await provider.synthesize("some text to speak")
    assert result.tier == "local"
    assert result.audio  # never empty
    assert result.audio[:4] == b"RIFF"  # a real, valid WAV header, not fake bytes
