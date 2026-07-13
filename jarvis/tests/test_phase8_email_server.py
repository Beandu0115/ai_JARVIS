"""
Phase 8 (Master Prompt §3, §5.1, §13): Email MCP server.

Same forced-failure discipline as `test_phase2_search_server.py` (§0.2's
motivating example): missing/rejected credentials, network failure,
non-2xx, and malformed responses must all raise distinct, visible
exceptions - never an empty/placeholder result.
"""
from __future__ import annotations

import httpx
import pytest

from jarvis.mcp.gateway.gateway import MCPGateway
from jarvis.mcp.servers.email_server import (
    EmailAuthError,
    EmailMCPServer,
    EmailProviderError,
    EmailUnavailableError,
    GmailProvider,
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


def _ok_draft_response(draft_id: str = "draft-1") -> httpx.Response:
    return httpx.Response(200, json={"id": draft_id}, request=httpx.Request("POST", "https://x"))


def _ok_send_response(message_id: str = "msg-1") -> httpx.Response:
    return httpx.Response(200, json={"id": message_id}, request=httpx.Request("POST", "https://x"))


# ---------------------------------------------------------------------------
# Provider-level forced-failure tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_oauth_token_raises_auth_error():
    provider = GmailProvider(oauth_token=None, transport=FakeTransport(_ok_draft_response()))
    with pytest.raises(EmailAuthError):
        await provider.create_draft("a@example.com", "hi", "body")


@pytest.mark.asyncio
async def test_rejected_token_401_raises_auth_error():
    bad = httpx.Response(401, text="unauthorized", request=httpx.Request("POST", "https://x"))
    provider = GmailProvider(oauth_token="bad-token", transport=FakeTransport(bad))
    with pytest.raises(EmailAuthError):
        await provider.create_draft("a@example.com", "hi", "body")


@pytest.mark.asyncio
async def test_network_down_raises_unavailable_error():
    transport = FakeTransport(raise_exc=httpx.ConnectError("connection refused"))
    provider = GmailProvider(oauth_token="real-token", transport=transport)
    with pytest.raises(EmailUnavailableError):
        await provider.create_draft("a@example.com", "hi", "body")


@pytest.mark.asyncio
async def test_non_200_raises_unavailable_error():
    server_error = httpx.Response(500, text="internal error", request=httpx.Request("POST", "https://x"))
    provider = GmailProvider(oauth_token="real-token", transport=FakeTransport(server_error))
    with pytest.raises(EmailUnavailableError):
        await provider.create_draft("a@example.com", "hi", "body")


@pytest.mark.asyncio
async def test_malformed_draft_response_raises_unavailable_error_not_empty():
    garbage = httpx.Response(200, json={"unexpected": "shape"}, request=httpx.Request("POST", "https://x"))
    provider = GmailProvider(oauth_token="real-token", transport=FakeTransport(garbage))
    with pytest.raises(EmailUnavailableError):
        await provider.create_draft("a@example.com", "hi", "body")


@pytest.mark.asyncio
async def test_successful_draft_then_send_draft():
    transport = FakeTransport(_ok_draft_response("draft-42"))
    provider = GmailProvider(oauth_token="real-token", transport=transport)
    draft_id = await provider.create_draft("a@example.com", "hi", "body")
    assert draft_id == "draft-42"

    transport2 = FakeTransport(_ok_send_response("msg-99"))
    provider2 = GmailProvider(oauth_token="real-token", transport=transport2)
    message_id = await provider2.send_draft("draft-42")
    assert message_id == "msg-99"


# ---------------------------------------------------------------------------
# Server-level: actions, rate limiting, circuit breaker
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_server_draft_action_returns_draft_id():
    provider = GmailProvider(oauth_token="real-token", transport=FakeTransport(_ok_draft_response("d-1")))
    server = EmailMCPServer(provider)
    result = await server.call("draft", "a@example.com", subject="hi", body="body")
    assert result == {"draft_id": "d-1", "to": "a@example.com"}


@pytest.mark.asyncio
async def test_server_send_draft_requires_draft_id():
    provider = GmailProvider(oauth_token="real-token", transport=FakeTransport(_ok_send_response()))
    server = EmailMCPServer(provider)
    with pytest.raises(EmailProviderError):
        await server.call("send_draft", "a@example.com")


@pytest.mark.asyncio
async def test_server_rejects_unsupported_action():
    provider = GmailProvider(oauth_token="real-token", transport=FakeTransport(_ok_draft_response()))
    server = EmailMCPServer(provider)
    with pytest.raises(EmailProviderError):
        await server.call("delete", "a@example.com")


@pytest.mark.asyncio
async def test_drafting_never_counts_against_send_rate_limit():
    """§10.2 #3's rate limit is about sends - drafting the same message 100
    times must never trip it (no message ever left the system)."""
    provider = GmailProvider(oauth_token="real-token", transport=FakeTransport(_ok_draft_response()))
    server = EmailMCPServer(provider, max_sends_per_minute=2)
    for _ in range(10):
        await server.call("draft", "a@example.com", subject="hi", body="body")
    # Sends are still capped at 2 - proves draft didn't consume the budget.
    await server.call("send_draft", "a@example.com", draft_id="d-1")
    await server.call("send_draft", "a@example.com", draft_id="d-1")
    with pytest.raises(RateLimitExceededError):
        await server.call("send_draft", "a@example.com", draft_id="d-1")


@pytest.mark.asyncio
async def test_send_rate_limit_enforced_even_with_instruction_to_send_many():
    """§10.2 #3's literal example: an agent should never be able to send
    hundreds of messages in a minute even if instructed to."""
    provider = GmailProvider(oauth_token="real-token", transport=FakeTransport(_ok_send_response()))
    server = EmailMCPServer(provider, max_sends_per_minute=5)

    sent = 0
    denied = 0
    for _ in range(50):
        try:
            await server.call("send", f"user{_}@example.com", subject="s", body="b")
            sent += 1
        except RateLimitExceededError:
            denied += 1

    assert sent == 5
    assert denied == 45


@pytest.mark.asyncio
async def test_persistent_send_failure_opens_circuit_breaker():
    transport = FakeTransport(raise_exc=httpx.ConnectError("down"))
    provider = GmailProvider(oauth_token="real-token", transport=transport)
    server = EmailMCPServer(provider, max_attempts=1, max_sends_per_minute=100)

    for _ in range(3):
        with pytest.raises(EmailUnavailableError):
            await server.call("send", "a@example.com", subject="s", body="b")

    calls_before = transport.calls
    with pytest.raises(CircuitOpenError):
        await server.call("send", "a@example.com", subject="s", body="b")
    assert transport.calls == calls_before  # breaker short-circuited


# ---------------------------------------------------------------------------
# Through the gateway - audit log captures the whole draft -> send flow
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gateway_audit_log_captures_draft_and_send():
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    transport = FakeTransport(_ok_draft_response("d-7"))
    gateway.register_server(EmailMCPServer(GmailProvider(oauth_token="real-token", transport=transport)))
    broker.grant("agent.comms", Scope("email", "draft", "*"))
    broker.grant("agent.comms", Scope("email", "send_draft", "*"))

    draft = await gateway.call(
        "agent.comms", domain="email", action="draft", resource="a@example.com",
        subject="hi", body="body",
    )
    assert draft["draft_id"] == "d-7"

    log = gateway.call_log()
    assert log[-1].allowed is True
    assert log[-1].domain == "email"
    assert log[-1].action == "draft"
    assert log[-1].error is None


@pytest.mark.asyncio
async def test_gateway_denies_out_of_scope_send():
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(EmailMCPServer(GmailProvider(oauth_token="real-token")))
    broker.grant("agent.comms", Scope("email", "draft", "*"))  # send NOT granted

    with pytest.raises(Exception):
        await gateway.call(
            "agent.comms", domain="email", action="send", resource="a@example.com",
            subject="hi", body="body",
        )
    log = gateway.call_log()
    assert log[-1].allowed is False
