import httpx
import pytest

from jarvis.mcp.gateway.gateway import MCPGateway, ToolExecutionError
from jarvis.mcp.servers.search_server import (
    BraveSearchProvider,
    SearchAuthError,
    SearchMCPServer,
    SearchUnavailableError,
)
from jarvis.security.permission_broker import PermissionBroker, Scope


class FakeTransport:
    """Injectable transport - lets tests force specific failure modes without a real API call."""

    def __init__(self, response: httpx.Response | None = None, raise_exc: Exception | None = None):
        self._response = response
        self._raise_exc = raise_exc
        self.calls = 0

    async def get(self, url, *, headers, params):
        self.calls += 1
        if self._raise_exc:
            raise self._raise_exc
        return self._response


def _ok_response(n_results: int = 2) -> httpx.Response:
    results = [
        {"title": f"Result {i}", "url": f"https://example.com/{i}", "description": f"snippet {i}"}
        for i in range(n_results)
    ]
    return httpx.Response(200, json={"web": {"results": results}}, request=httpx.Request("GET", "https://x"))


# ---------------------------------------------------------------------------
# Provider-level forced-failure tests (Phase 2 Definition of Done)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_api_key_raises_auth_error_not_empty_list():
    provider = BraveSearchProvider(api_key=None, transport=FakeTransport(_ok_response()))
    with pytest.raises(SearchAuthError):
        await provider.search("jarvis ai os")


@pytest.mark.asyncio
async def test_bad_api_key_401_raises_auth_error():
    bad_response = httpx.Response(401, text="unauthorized", request=httpx.Request("GET", "https://x"))
    provider = BraveSearchProvider(api_key="bad-key", transport=FakeTransport(bad_response))
    with pytest.raises(SearchAuthError):
        await provider.search("jarvis ai os")


@pytest.mark.asyncio
async def test_network_down_raises_unavailable_error_not_empty_list():
    transport = FakeTransport(raise_exc=httpx.ConnectError("connection refused"))
    provider = BraveSearchProvider(api_key="real-key", transport=transport)
    with pytest.raises(SearchUnavailableError):
        await provider.search("jarvis ai os")


@pytest.mark.asyncio
async def test_non_200_status_raises_unavailable_error():
    server_error = httpx.Response(500, text="internal error", request=httpx.Request("GET", "https://x"))
    provider = BraveSearchProvider(api_key="real-key", transport=FakeTransport(server_error))
    with pytest.raises(SearchUnavailableError):
        await provider.search("jarvis ai os")


@pytest.mark.asyncio
async def test_malformed_response_raises_unavailable_error_not_empty_list():
    """A markup/schema change upstream must be a visible error, not [] (this is the exact
    root-cause pattern §0.2 names: bot detection / changed markup silently returning empty)."""
    garbage = httpx.Response(200, json={"unexpected": "shape"}, request=httpx.Request("GET", "https://x"))
    provider = BraveSearchProvider(api_key="real-key", transport=FakeTransport(garbage))
    with pytest.raises(SearchUnavailableError):
        await provider.search("jarvis ai os")


@pytest.mark.asyncio
async def test_successful_query_returns_real_results():
    provider = BraveSearchProvider(api_key="real-key", transport=FakeTransport(_ok_response(3)))
    results = await provider.search("jarvis ai os", count=3)
    assert len(results) == 3
    assert results[0].title == "Result 0"
    assert results[0].url == "https://example.com/0"


# ---------------------------------------------------------------------------
# Server + circuit breaker tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_server_retries_transient_failure_then_succeeds():
    """First call fails (network blip), second succeeds - retry-with-backoff (§11.3) working."""

    class FlakyTwiceTransport:
        def __init__(self):
            self.calls = 0

        async def get(self, url, *, headers, params):
            self.calls += 1
            if self.calls == 1:
                raise httpx.ConnectError("transient")
            return _ok_response(1)

    transport = FlakyTwiceTransport()
    provider = BraveSearchProvider(api_key="real-key", transport=transport)
    server = SearchMCPServer(provider, max_attempts=3)

    results = await server.call("query", "jarvis ai os")
    assert transport.calls == 2
    assert len(results) == 1


@pytest.mark.asyncio
async def test_server_persistent_failure_opens_circuit_breaker():
    transport = FakeTransport(raise_exc=httpx.ConnectError("down"))
    provider = BraveSearchProvider(api_key="real-key", transport=transport)
    server = SearchMCPServer(provider, max_attempts=1)

    # Trip the cloud-tier breaker (failure_threshold=3, no local provider
    # registered here so the failure still surfaces as SearchUnavailableError
    # once the router's local fallback is also exhausted/absent).
    for _ in range(3):
        with pytest.raises(SearchUnavailableError):
            await server.call("query", "jarvis ai os")

    assert server._router._cloud_breaker.state.value == "open"

    # Next call must be rejected immediately by the breaker, not attempt the network again.
    # The router catches the breaker's CircuitOpenError and (with no local
    # fallback registered) surfaces it as SearchUnavailableError - a caller
    # of SearchMCPServer never has to know it's a router with two tiers
    # internally, only that the call failed with a typed search error.
    calls_before = transport.calls
    with pytest.raises(SearchUnavailableError):
        await server.call("query", "jarvis ai os")
    assert transport.calls == calls_before  # breaker short-circuited - no new network attempt


@pytest.mark.asyncio
async def test_server_rejects_unsupported_action():
    provider = BraveSearchProvider(api_key="real-key", transport=FakeTransport(_ok_response()))
    server = SearchMCPServer(provider)
    with pytest.raises(Exception):
        await server.call("delete", "jarvis ai os")


# ---------------------------------------------------------------------------
# End-to-end through the MCP gateway (matches Phase 1's pattern)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gateway_surfaces_search_failure_as_tool_execution_error():
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    provider = BraveSearchProvider(api_key=None, transport=FakeTransport(_ok_response()))
    gateway.register_server(SearchMCPServer(provider))

    broker.grant("agent.research", Scope("search", "query", "*"))

    with pytest.raises(ToolExecutionError):
        await gateway.call(
            agent_id="agent.research", domain="search", action="query", resource="jarvis ai os"
        )

    # The failure must be in the audit log with its error, not silently dropped.
    log = gateway.call_log()
    assert log[-1].allowed is True  # permission was fine
    assert log[-1].error is not None  # but the tool call itself failed visibly


@pytest.mark.asyncio
async def test_gateway_returns_real_results_on_success():
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    provider = BraveSearchProvider(api_key="real-key", transport=FakeTransport(_ok_response(2)))
    gateway.register_server(SearchMCPServer(provider))

    broker.grant("agent.research", Scope("search", "query", "*"))

    results = await gateway.call(
        agent_id="agent.research", domain="search", action="query", resource="jarvis ai os"
    )
    assert len(results) == 2
    assert results[0]["url"] == "https://example.com/0"
