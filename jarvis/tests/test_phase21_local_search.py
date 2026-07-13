"""
Phase 21 (Master Prompt §25): self-hosted search fallback.

Definition of Done: with `JARVIS_SEARCH_API_KEY` unset, a search call
routes to `LocalSearchProvider` and returns real, typed results (or a
typed error if the local instance isn't running) - never the
silent-empty-list failure §0.2/§0.3 warn about. These tests cover both
halves of that: the `LocalSearchProvider` (SearXNG JSON API) forced-
failure/success cases, and `SearchRouter`'s cloud-preferred/local-fallback
switch itself.
"""
from __future__ import annotations

import httpx
import pytest

from jarvis.mcp.gateway.gateway import MCPGateway, ToolExecutionError
from jarvis.mcp.servers.search_server import (
    BraveSearchProvider,
    LocalSearchProvider,
    LocalSearchUnavailableError,
    SearchMCPServer,
    SearchRouter,
    SearchUnavailableError,
)
from jarvis.security.permission_broker import PermissionBroker, Scope


class FakeTransport:
    def __init__(self, response: httpx.Response | None = None, raise_exc: Exception | None = None):
        self._response = response
        self._raise_exc = raise_exc
        self.calls = 0

    async def get(self, url, *, headers, params):
        self.calls += 1
        if self._raise_exc:
            raise self._raise_exc
        return self._response


def _ok_local_response(n_results: int = 2) -> httpx.Response:
    results = [
        {"title": f"Local Result {i}", "url": f"https://local.example/{i}", "content": f"snippet {i}"}
        for i in range(n_results)
    ]
    return httpx.Response(200, json={"results": results}, request=httpx.Request("GET", "https://x"))


def _ok_cloud_response(n_results: int = 2) -> httpx.Response:
    results = [
        {"title": f"Cloud Result {i}", "url": f"https://cloud.example/{i}", "description": f"snippet {i}"}
        for i in range(n_results)
    ]
    return httpx.Response(200, json={"web": {"results": results}}, request=httpx.Request("GET", "https://x"))


# ---------------------------------------------------------------------------
# LocalSearchProvider - same forced-failure discipline as BraveSearchProvider
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_local_provider_returns_real_typed_results():
    provider = LocalSearchProvider(transport=FakeTransport(_ok_local_response(3)))
    results = await provider.search("jarvis ai os", count=3)
    assert len(results) == 3
    assert results[0].title == "Local Result 0"
    assert results[0].url == "https://local.example/0"


@pytest.mark.asyncio
async def test_local_instance_not_running_raises_typed_error_not_empty_list():
    transport = FakeTransport(raise_exc=httpx.ConnectError("connection refused"))
    provider = LocalSearchProvider(transport=transport)
    with pytest.raises(LocalSearchUnavailableError):
        await provider.search("jarvis ai os")


@pytest.mark.asyncio
async def test_local_non_200_raises_typed_error():
    bad = httpx.Response(503, text="service unavailable", request=httpx.Request("GET", "https://x"))
    provider = LocalSearchProvider(transport=FakeTransport(bad))
    with pytest.raises(LocalSearchUnavailableError):
        await provider.search("jarvis ai os")


@pytest.mark.asyncio
async def test_local_malformed_response_raises_typed_error_not_empty_list():
    garbage = httpx.Response(200, json={"unexpected": "shape"}, request=httpx.Request("GET", "https://x"))
    provider = LocalSearchProvider(transport=FakeTransport(garbage))
    with pytest.raises(LocalSearchUnavailableError):
        await provider.search("jarvis ai os")


@pytest.mark.asyncio
async def test_local_search_unavailable_is_a_search_unavailable_error():
    """Subclass relationship (§0.12): existing `except SearchUnavailableError`
    call sites must keep catching local-tier failures too."""
    assert issubclass(LocalSearchUnavailableError, SearchUnavailableError)


# ---------------------------------------------------------------------------
# SearchRouter - cloud-preferred, local-fallback hybrid switch (§4.2 shape)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_api_key_routes_straight_to_local_provider():
    """The Phase 21 Definition of Done's headline scenario: no
    JARVIS_SEARCH_API_KEY -> BraveSearchProvider raises SearchAuthError on
    the first attempt -> router falls back to LocalSearchProvider and
    returns real results, degraded=True."""
    cloud = BraveSearchProvider(api_key=None, transport=FakeTransport(_ok_cloud_response()))
    local = LocalSearchProvider(transport=FakeTransport(_ok_local_response(2)))
    router = SearchRouter(cloud_provider=cloud, local_provider=local)

    results, degraded = await router.search("jarvis ai os")
    assert degraded is True
    assert len(results) == 2
    assert results[0].url == "https://local.example/0"


@pytest.mark.asyncio
async def test_cloud_configured_and_healthy_is_preferred_not_degraded():
    cloud = BraveSearchProvider(api_key="real-key", transport=FakeTransport(_ok_cloud_response(2)))
    local = LocalSearchProvider(transport=FakeTransport(_ok_local_response(2)))
    router = SearchRouter(cloud_provider=cloud, local_provider=local)

    results, degraded = await router.search("jarvis ai os")
    assert degraded is False
    assert results[0].url == "https://cloud.example/0"


@pytest.mark.asyncio
async def test_cloud_network_failure_falls_back_to_local():
    cloud = BraveSearchProvider(api_key="real-key", transport=FakeTransport(raise_exc=httpx.ConnectError("down")))
    local = LocalSearchProvider(transport=FakeTransport(_ok_local_response(1)))
    router = SearchRouter(cloud_provider=cloud, local_provider=local, max_attempts=1)

    results, degraded = await router.search("jarvis ai os")
    assert degraded is True
    assert results[0].url == "https://local.example/0"


@pytest.mark.asyncio
async def test_no_cloud_and_local_also_down_raises_typed_error_not_empty_list():
    local = LocalSearchProvider(transport=FakeTransport(raise_exc=httpx.ConnectError("refused")))
    router = SearchRouter(cloud_provider=None, local_provider=local)

    with pytest.raises(SearchUnavailableError):
        await router.search("jarvis ai os")


@pytest.mark.asyncio
async def test_no_cloud_and_no_local_configured_raises_typed_error():
    router = SearchRouter(cloud_provider=None, local_provider=None)
    with pytest.raises(SearchUnavailableError):
        await router.search("jarvis ai os")


# ---------------------------------------------------------------------------
# End-to-end through SearchMCPServer + MCP gateway
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_server_local_only_no_cloud_key_configured():
    """Mirrors real deployment shape when JARVIS_SEARCH_API_KEY is unset:
    the server is still registered (Phase 21 removes the old
    register-only-if-key-present gate) and answers from local search."""
    local = LocalSearchProvider(transport=FakeTransport(_ok_local_response(2)))
    server = SearchMCPServer(provider=None, local_provider=local)

    results = await server.call("query", "jarvis ai os")
    assert len(results) == 2
    assert results[0]["degraded"] is True


@pytest.mark.asyncio
async def test_gateway_end_to_end_local_fallback_when_cloud_unconfigured():
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    local = LocalSearchProvider(transport=FakeTransport(_ok_local_response(2)))
    gateway.register_server(SearchMCPServer(provider=None, local_provider=local))
    broker.grant("agent.research", Scope("search", "query", "*"))

    results = await gateway.call(
        agent_id="agent.research", domain="search", action="query", resource="jarvis ai os"
    )
    assert len(results) == 2
    assert results[0]["degraded"] is True


@pytest.mark.asyncio
async def test_gateway_surfaces_total_failure_when_both_tiers_down():
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    local = LocalSearchProvider(transport=FakeTransport(raise_exc=httpx.ConnectError("refused")))
    gateway.register_server(SearchMCPServer(provider=None, local_provider=local))
    broker.grant("agent.research", Scope("search", "query", "*"))

    with pytest.raises(ToolExecutionError):
        await gateway.call(
            agent_id="agent.research", domain="search", action="query", resource="jarvis ai os"
        )
    log = gateway.call_log()
    assert log[-1].allowed is True
    assert log[-1].error is not None
