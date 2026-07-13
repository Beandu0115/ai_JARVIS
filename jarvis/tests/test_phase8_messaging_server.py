"""
Phase 8 (Master Prompt §3, §5.1, §13): Messaging (Slack) MCP server.

Slack's own failure shape is the interesting one here: it returns HTTP 200
even for API-level errors (`{"ok": false, "error": "..."}`), which is
exactly the "looks like success but isn't" pattern §0.2 exists to catch -
so there's a dedicated test for it, distinct from a real network/HTTP
failure.
"""
from __future__ import annotations

import httpx
import pytest

from jarvis.mcp.gateway.gateway import MCPGateway, ToolExecutionError
from jarvis.mcp.servers.messaging_server import (
    MessagingAuthError,
    MessagingMCPServer,
    MessagingProviderError,
    MessagingUnavailableError,
    SlackProvider,
)
from jarvis.resilience.circuit_breaker import CircuitOpenError
from jarvis.resilience.rate_limiter import RateLimitExceededError
from jarvis.security.permission_broker import PermissionBroker, Scope


class FakeTransport:
    def __init__(self, response: httpx.Response | None = None, raise_exc: Exception | None = None):
        self._response = response
        self._raise_exc = raise_exc
        self.calls = 0

    async def post(self, url, *, headers, json):
        self.calls += 1
        if self._raise_exc:
            raise self._raise_exc
        return self._response


def _ok_response(ts: str = "1234.5678") -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "ts": ts}, request=httpx.Request("POST", "https://x"))


def _slack_error_response(error: str = "channel_not_found") -> httpx.Response:
    return httpx.Response(200, json={"ok": False, "error": error}, request=httpx.Request("POST", "https://x"))


# ---------------------------------------------------------------------------
# Provider-level forced-failure tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_bot_token_raises_auth_error():
    provider = SlackProvider(bot_token=None, transport=FakeTransport(_ok_response()))
    with pytest.raises(MessagingAuthError):
        await provider.send_message("#general", "hi")


@pytest.mark.asyncio
async def test_http_401_raises_auth_error():
    bad = httpx.Response(401, text="unauthorized", request=httpx.Request("POST", "https://x"))
    provider = SlackProvider(bot_token="bad-token", transport=FakeTransport(bad))
    with pytest.raises(MessagingAuthError):
        await provider.send_message("#general", "hi")


@pytest.mark.asyncio
async def test_slack_ok_false_invalid_auth_raises_auth_error_not_silent_success():
    provider = SlackProvider(bot_token="revoked-token", transport=FakeTransport(_slack_error_response("invalid_auth")))
    with pytest.raises(MessagingAuthError):
        await provider.send_message("#general", "hi")


@pytest.mark.asyncio
async def test_slack_ok_false_other_error_raises_unavailable_not_silent_success():
    """The exact §0.2 trap: HTTP 200, but the send did not actually happen."""
    provider = SlackProvider(bot_token="real-token", transport=FakeTransport(_slack_error_response("channel_not_found")))
    with pytest.raises(MessagingUnavailableError):
        await provider.send_message("#nonexistent", "hi")


@pytest.mark.asyncio
async def test_network_down_raises_unavailable_error():
    transport = FakeTransport(raise_exc=httpx.ConnectError("refused"))
    provider = SlackProvider(bot_token="real-token", transport=transport)
    with pytest.raises(MessagingUnavailableError):
        await provider.send_message("#general", "hi")


@pytest.mark.asyncio
async def test_non_200_raises_unavailable_error():
    server_error = httpx.Response(500, text="err", request=httpx.Request("POST", "https://x"))
    provider = SlackProvider(bot_token="real-token", transport=FakeTransport(server_error))
    with pytest.raises(MessagingUnavailableError):
        await provider.send_message("#general", "hi")


@pytest.mark.asyncio
async def test_malformed_ok_true_response_raises_unavailable_error():
    garbage = httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", "https://x"))
    provider = SlackProvider(bot_token="real-token", transport=FakeTransport(garbage))
    with pytest.raises(MessagingUnavailableError):
        await provider.send_message("#general", "hi")


@pytest.mark.asyncio
async def test_successful_send_returns_ts():
    provider = SlackProvider(bot_token="real-token", transport=FakeTransport(_ok_response("999.111")))
    ts = await provider.send_message("#general", "hi")
    assert ts == "999.111"


# ---------------------------------------------------------------------------
# Server-level: rate limiting, circuit breaker, action validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_server_rejects_unsupported_action():
    provider = SlackProvider(bot_token="real-token", transport=FakeTransport(_ok_response()))
    server = MessagingMCPServer(provider)
    with pytest.raises(MessagingProviderError):
        await server.call("draft", "#general", text="hi")


@pytest.mark.asyncio
async def test_server_requires_text():
    provider = SlackProvider(bot_token="real-token", transport=FakeTransport(_ok_response()))
    server = MessagingMCPServer(provider)
    with pytest.raises(MessagingProviderError):
        await server.call("send", "#general")


@pytest.mark.asyncio
async def test_rate_limit_prevents_bulk_send_even_if_instructed():
    provider = SlackProvider(bot_token="real-token", transport=FakeTransport(_ok_response()))
    server = MessagingMCPServer(provider, max_sends_per_minute=3)

    sent = 0
    denied = 0
    for i in range(20):
        try:
            await server.call("send", "#general", text=f"message {i}")
            sent += 1
        except RateLimitExceededError:
            denied += 1
    assert sent == 3
    assert denied == 17


@pytest.mark.asyncio
async def test_persistent_failure_opens_circuit_breaker():
    transport = FakeTransport(raise_exc=httpx.ConnectError("down"))
    provider = SlackProvider(bot_token="real-token", transport=transport)
    server = MessagingMCPServer(provider, max_attempts=1, max_sends_per_minute=100)

    for _ in range(3):
        with pytest.raises(MessagingUnavailableError):
            await server.call("send", "#general", text="hi")

    calls_before = transport.calls
    with pytest.raises(CircuitOpenError):
        await server.call("send", "#general", text="hi")
    assert transport.calls == calls_before


# ---------------------------------------------------------------------------
# Through the gateway
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gateway_surfaces_messaging_failure_visibly():
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(MessagingMCPServer(SlackProvider(bot_token=None)))
    broker.grant("agent.comms", Scope("messaging", "send", "*"))

    with pytest.raises(ToolExecutionError):
        await gateway.call("agent.comms", domain="messaging", action="send", resource="#general", text="hi")

    log = gateway.call_log()
    assert log[-1].allowed is True
    assert log[-1].error is not None
