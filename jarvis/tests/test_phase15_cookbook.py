"""
Phase 15 (Master Prompt §21): Model Cookbook.

Same forced-failure discipline as every other real-API surface here: a
forced "Ollama unreachable" call must produce a visible typed error from
`build_cookbook_report`, never a silently empty installed-models list
(§21's own Definition of Done, §0.2).
"""
from __future__ import annotations

import httpx
import pytest

from jarvis.models.cookbook import (
    HardwareInfo,
    InstalledModel,
    OllamaClient,
    OllamaUnavailableError,
    ModelRecommendation,
    build_cookbook_report,
    detect_hardware,
    recommend,
)


class FakeTransport:
    def __init__(self, response: httpx.Response | None = None, raise_exc: Exception | None = None):
        self._response = response
        self._raise_exc = raise_exc

    async def get(self, url, *, headers):
        if self._raise_exc:
            raise self._raise_exc
        return self._response


def _ok_tags_response(models: list[dict]) -> httpx.Response:
    return httpx.Response(200, json={"models": models}, request=httpx.Request("GET", "https://x"))


# ---------------------------------------------------------------------------
# Forced-failure tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ollama_unreachable_raises_typed_error_not_empty_list():
    transport = FakeTransport(raise_exc=httpx.ConnectError("connection refused"))
    client = OllamaClient(transport=transport)
    with pytest.raises(OllamaUnavailableError):
        await client.list_installed_models()


@pytest.mark.asyncio
async def test_ollama_non_200_raises_typed_error():
    bad = httpx.Response(500, text="server error", request=httpx.Request("GET", "https://x"))
    client = OllamaClient(transport=FakeTransport(bad))
    with pytest.raises(OllamaUnavailableError):
        await client.list_installed_models()


@pytest.mark.asyncio
async def test_ollama_malformed_body_raises_typed_error_not_empty_list():
    garbage = httpx.Response(200, json={"unexpected": "shape"}, request=httpx.Request("GET", "https://x"))
    client = OllamaClient(transport=FakeTransport(garbage))
    with pytest.raises(OllamaUnavailableError):
        await client.list_installed_models()


@pytest.mark.asyncio
async def test_build_cookbook_report_propagates_ollama_failure():
    """The end-to-end entrypoint must never swallow this into an empty
    report - the whole point of this test (§21's Definition of Done)."""
    transport = FakeTransport(raise_exc=httpx.ConnectError("refused"))
    client = OllamaClient(transport=transport)
    with pytest.raises(OllamaUnavailableError):
        await build_cookbook_report(client, hardware=HardwareInfo(cpu_count=8, total_ram_gb=16.0))


# ---------------------------------------------------------------------------
# Success paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_installed_models_parses_real_shape():
    response = _ok_tags_response([{"name": "llama3:8b", "size": 4_000_000_000}])
    client = OllamaClient(transport=FakeTransport(response))
    models = await client.list_installed_models()
    assert models == [InstalledModel(name="llama3:8b", size_bytes=4_000_000_000)]


def test_recommend_with_no_models_installed_is_not_an_error():
    result = recommend([], HardwareInfo(cpu_count=8, total_ram_gb=64.0))
    assert result.model_name is None
    assert "no local models installed" in result.reason


def test_recommend_prefers_largest_model_on_high_ram_hardware():
    models = [InstalledModel(name="llama3:7b"), InstalledModel(name="llama3:70b")]
    hardware = HardwareInfo(cpu_count=16, total_ram_gb=64.0)
    result = recommend(models, hardware)
    assert result.model_name == "llama3:70b"


def test_recommend_prefers_smallest_model_on_low_ram_hardware():
    models = [InstalledModel(name="llama3:7b"), InstalledModel(name="llama3:70b")]
    hardware = HardwareInfo(cpu_count=4, total_ram_gb=8.0)
    result = recommend(models, hardware)
    assert result.model_name == "llama3:7b"


def test_recommend_prefers_largest_when_gpu_detected_even_with_low_ram():
    models = [InstalledModel(name="llama3:8b"), InstalledModel(name="llama3:34b")]
    hardware = HardwareInfo(cpu_count=8, total_ram_gb=16.0, gpu_name="NVIDIA RTX 4090")
    result = recommend(models, hardware)
    assert result.model_name == "llama3:34b"
    assert "GPU" in result.reason


def test_detect_hardware_returns_positive_cpu_count():
    hardware = detect_hardware()
    assert hardware.cpu_count >= 1
    assert hardware.total_ram_gb >= 0.0


@pytest.mark.asyncio
async def test_end_to_end_report_with_working_ollama():
    response = _ok_tags_response([{"name": "phi3:3.8b", "size": 2_000_000_000}])
    client = OllamaClient(transport=FakeTransport(response))
    report = await build_cookbook_report(client, hardware=HardwareInfo(cpu_count=4, total_ram_gb=8.0))
    assert report.installed_models == [InstalledModel(name="phi3:3.8b", size_bytes=2_000_000_000)]
    assert isinstance(report.recommendation, ModelRecommendation)
    assert report.recommendation.model_name == "phi3:3.8b"
