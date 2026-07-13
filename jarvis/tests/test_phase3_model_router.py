import httpx
import pytest

from jarvis.models.providers.cloud_provider import CloudModelProvider
from jarvis.models.providers.local_provider import LocalModelProvider
from jarvis.models.router.model_router import (
    ModelNotFoundError,
    ModelRouter,
    ModelUnavailableError,
)


class FakeLLMTransport:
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


def _ok_response(text: str = "cloud says hi") -> httpx.Response:
    return httpx.Response(200, json={"text": text}, request=httpx.Request("POST", "https://x"))


def _make_router(cloud_transport, local_backend=None) -> ModelRouter:
    router = ModelRouter(max_attempts=2)
    cloud = CloudModelProvider(
        name="cloud-main", api_url="https://api.example.com/v1/complete", api_key="real-key",
        transport=cloud_transport,
    )
    local = LocalModelProvider(name="local-default", backend=local_backend)
    router.register(cloud, is_default=True)
    router.register(local, is_default=True)
    return router


# ---------------------------------------------------------------------------
# Automatic mode: cloud-preferred, local-fallback (§4.2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_automatic_uses_cloud_when_healthy():
    router = _make_router(FakeLLMTransport(_ok_response("hello from cloud")))
    response = await router.route("hi")
    assert response.tier == "cloud"
    assert response.degraded is False
    assert response.text == "hello from cloud"


@pytest.mark.asyncio
async def test_automatic_falls_back_to_local_when_network_down():
    """This is Phase 3's Definition of Done: killing network mid-session demonstrably
    falls back to local rather than hanging or silently failing."""
    transport = FakeLLMTransport(raise_exc=httpx.ConnectError("network unreachable"))
    router = _make_router(transport)

    response = await router.route("hi")

    assert response.tier == "local"
    assert response.degraded is True
    assert "local-fallback" in response.text


@pytest.mark.asyncio
async def test_automatic_fallback_repeats_across_multiple_calls_without_hanging():
    transport = FakeLLMTransport(raise_exc=httpx.ConnectError("still down"))
    router = _make_router(transport)

    for _ in range(3):
        response = await router.route("hi")
        assert response.tier == "local"
        assert response.degraded is True


@pytest.mark.asyncio
async def test_automatic_raises_if_no_local_fallback_registered():
    router = ModelRouter(max_attempts=1)
    cloud = CloudModelProvider(
        name="cloud-only", api_url="https://api.example.com/v1/complete", api_key="real-key",
        transport=FakeLLMTransport(raise_exc=httpx.ConnectError("down")),
    )
    router.register(cloud, is_default=True)

    with pytest.raises(ModelUnavailableError):
        await router.route("hi")


# ---------------------------------------------------------------------------
# Explicit mode: the model switcher - user intent is respected, not overridden
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_explicit_model_selection_uses_exactly_that_model():
    router = _make_router(FakeLLMTransport(_ok_response("cloud reply")))
    response = await router.route("hi", model="cloud-main")
    assert response.model_name == "cloud-main"
    assert response.tier == "cloud"


@pytest.mark.asyncio
async def test_explicit_local_model_selection_bypasses_cloud_entirely():
    transport = FakeLLMTransport(_ok_response("should not be called"))
    router = _make_router(transport)

    response = await router.route("hi", model="local-default")

    assert response.model_name == "local-default"
    assert response.tier == "local"
    assert transport.calls == 0  # cloud was never touched - explicit local means local only


@pytest.mark.asyncio
async def test_explicit_unknown_model_name_raises_model_not_found():
    router = _make_router(FakeLLMTransport(_ok_response()))
    with pytest.raises(ModelNotFoundError):
        await router.route("hi", model="gpt-nonexistent")


@pytest.mark.asyncio
async def test_explicit_failing_model_raises_rather_than_silently_swapping_to_local():
    """The user picked this model on purpose - the router must not quietly
    substitute a different one, even though a working fallback exists."""
    transport = FakeLLMTransport(raise_exc=httpx.ConnectError("down"))
    router = _make_router(transport)

    with pytest.raises(ModelUnavailableError):
        await router.route("hi", model="cloud-main")

    # Confirm local was never silently used as a replacement.
    assert transport.calls >= 1  # cloud was genuinely attempted, not skipped


@pytest.mark.asyncio
async def test_list_models_reports_registered_models_and_health():
    router = _make_router(FakeLLMTransport(_ok_response()))
    statuses = {s.name: s for s in router.list_models()}

    assert "cloud-main" in statuses
    assert "local-default" in statuses
    assert statuses["cloud-main"].tier == "cloud"
    assert statuses["local-default"].tier == "local"
    assert statuses["cloud-main"].healthy is True


@pytest.mark.asyncio
async def test_list_models_reflects_open_circuit_after_repeated_explicit_failures():
    transport = FakeLLMTransport(raise_exc=httpx.ConnectError("down"))
    router = _make_router(transport)

    # Trip the cloud model's breaker via repeated explicit calls.
    for _ in range(3):
        with pytest.raises(ModelUnavailableError):
            await router.route("hi", model="cloud-main")

    statuses = {s.name: s for s in router.list_models()}
    assert statuses["cloud-main"].healthy is False


@pytest.mark.asyncio
async def test_switching_between_models_mid_session_respects_each_choice():
    """Simulates a user switching models within one session via the model switcher."""
    cloud_transport = FakeLLMTransport(_ok_response("cloud reply"))
    router = _make_router(cloud_transport)

    first = await router.route("hi", model="cloud-main")
    second = await router.route("hi", model="local-default")
    third = await router.route("hi", model="cloud-main")

    assert first.model_name == "cloud-main"
    assert second.model_name == "local-default"
    assert third.model_name == "cloud-main"
