"""
Phase 4 (Master Prompt §7) - STT half of the speech pipeline.

Mirrors test_phase3_model_router.py's structure exactly, since STTRouter
is the same hybrid-switch pattern applied to transcription instead of
text generation.
"""
import httpx
import pytest

from jarvis.speech.stt.cloud_provider import GroqWhisperProvider
from jarvis.speech.stt.local_provider import LocalWhisperProvider
from jarvis.speech.router.stt_router import (
    STTModelNotFoundError,
    STTRouter,
    STTUnavailableAllTiersError,
)


class FakeSTTTransport:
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


def _ok_response(text: str = "cloud transcript") -> httpx.Response:
    return httpx.Response(200, json={"text": text}, request=httpx.Request("POST", "https://x"))


def _make_router(cloud_transport, local_backend=None) -> STTRouter:
    router = STTRouter(max_attempts=2)
    cloud = GroqWhisperProvider(name="groq-main", api_key="real-key", transport=cloud_transport)
    local = LocalWhisperProvider(name="local-stt-default", backend=local_backend)
    router.register(cloud, is_default=True)
    router.register(local, is_default=True)
    return router


# ---------------------------------------------------------------------------
# Automatic mode: cloud-preferred, local-fallback (§4.2 pattern applied to §7)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_automatic_uses_cloud_when_healthy():
    router = _make_router(FakeSTTTransport(_ok_response("hello from cloud stt")))
    result = await router.transcribe(b"fake-audio-bytes")
    assert result.tier == "cloud"
    assert result.degraded is False
    assert result.text == "hello from cloud stt"


@pytest.mark.asyncio
async def test_automatic_falls_back_to_local_when_network_down():
    """Phase 4 STT-half Definition of Done: killing network mid-session
    demonstrably falls back to local transcription rather than hanging or
    silently failing."""
    transport = FakeSTTTransport(raise_exc=httpx.ConnectError("network unreachable"))
    router = _make_router(transport)

    result = await router.transcribe(b"fake-audio-bytes")

    assert result.tier == "local"
    assert result.degraded is True
    assert "local-fallback" in result.text


@pytest.mark.asyncio
async def test_automatic_fallback_repeats_across_multiple_calls_without_hanging():
    transport = FakeSTTTransport(raise_exc=httpx.ConnectError("still down"))
    router = _make_router(transport)

    for _ in range(3):
        result = await router.transcribe(b"audio")
        assert result.tier == "local"
        assert result.degraded is True


@pytest.mark.asyncio
async def test_automatic_raises_if_no_local_fallback_registered():
    router = STTRouter(max_attempts=1)
    cloud = GroqWhisperProvider(
        name="cloud-only", api_key="real-key",
        transport=FakeSTTTransport(raise_exc=httpx.ConnectError("down")),
    )
    router.register(cloud, is_default=True)

    with pytest.raises(STTUnavailableAllTiersError):
        await router.transcribe(b"audio")


# ---------------------------------------------------------------------------
# Explicit mode: caller intent is respected, not overridden
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_explicit_provider_selection_uses_exactly_that_provider():
    router = _make_router(FakeSTTTransport(_ok_response("cloud reply")))
    result = await router.transcribe(b"audio", provider="groq-main")
    assert result.provider_name == "groq-main"
    assert result.tier == "cloud"


@pytest.mark.asyncio
async def test_explicit_local_provider_selection_bypasses_cloud_entirely():
    transport = FakeSTTTransport(_ok_response("should not be called"))
    router = _make_router(transport)

    result = await router.transcribe(b"audio", provider="local-stt-default")

    assert result.provider_name == "local-stt-default"
    assert result.tier == "local"
    assert transport.calls == 0  # cloud was never touched


@pytest.mark.asyncio
async def test_explicit_unknown_provider_name_raises_model_not_found():
    router = _make_router(FakeSTTTransport(_ok_response()))
    with pytest.raises(STTModelNotFoundError):
        await router.transcribe(b"audio", provider="nonexistent-stt")


@pytest.mark.asyncio
async def test_explicit_failing_provider_raises_rather_than_silently_swapping_to_local():
    transport = FakeSTTTransport(raise_exc=httpx.ConnectError("down"))
    router = _make_router(transport)

    with pytest.raises(STTUnavailableAllTiersError):
        await router.transcribe(b"audio", provider="groq-main")

    assert transport.calls >= 1  # cloud was genuinely attempted, not skipped


@pytest.mark.asyncio
async def test_list_providers_reports_registered_providers_and_health():
    router = _make_router(FakeSTTTransport(_ok_response()))
    statuses = {s.name: s for s in router.list_providers()}

    assert "groq-main" in statuses
    assert "local-stt-default" in statuses
    assert statuses["groq-main"].tier == "cloud"
    assert statuses["local-stt-default"].tier == "local"
    assert statuses["groq-main"].healthy is True


@pytest.mark.asyncio
async def test_list_providers_reflects_open_circuit_after_repeated_explicit_failures():
    transport = FakeSTTTransport(raise_exc=httpx.ConnectError("down"))
    router = _make_router(transport)

    for _ in range(3):
        with pytest.raises(STTUnavailableAllTiersError):
            await router.transcribe(b"audio", provider="groq-main")

    statuses = {s.name: s for s in router.list_providers()}
    assert statuses["groq-main"].healthy is False


# ---------------------------------------------------------------------------
# Cloud provider in isolation - real API failure modes never look empty (§0.2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cloud_provider_raises_auth_error_when_key_missing():
    provider = GroqWhisperProvider(name="no-key", api_key=None, transport=FakeSTTTransport(_ok_response()))
    from jarvis.speech.stt.cloud_provider import STTAuthError

    with pytest.raises(STTAuthError):
        await provider.transcribe(b"audio")


@pytest.mark.asyncio
async def test_cloud_provider_raises_on_bad_credentials_http_status():
    bad_response = httpx.Response(401, json={"error": "bad key"}, request=httpx.Request("POST", "https://x"))
    provider = GroqWhisperProvider(name="bad-key", api_key="wrong", transport=FakeSTTTransport(bad_response))
    from jarvis.speech.stt.cloud_provider import STTAuthError

    with pytest.raises(STTAuthError):
        await provider.transcribe(b"audio")


@pytest.mark.asyncio
async def test_cloud_provider_raises_on_malformed_response_shape():
    malformed = httpx.Response(200, json={"unexpected": "shape"}, request=httpx.Request("POST", "https://x"))
    provider = GroqWhisperProvider(name="malformed", api_key="real-key", transport=FakeSTTTransport(malformed))
    from jarvis.speech.stt.cloud_provider import STTUnavailableError

    with pytest.raises(STTUnavailableError):
        await provider.transcribe(b"audio")


# ---------------------------------------------------------------------------
# Local provider in isolation - always callable, zero network dependency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_local_provider_never_touches_network_and_always_returns_a_result():
    provider = LocalWhisperProvider()
    result = await provider.transcribe(b"some audio bytes")
    assert result.tier == "local"
    assert result.text  # never empty
