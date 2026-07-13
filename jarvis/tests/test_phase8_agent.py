"""
Phase 8 (Master Prompt §5, §5.1, §10.2, §10.5, §13): CommunicationAgent.

Phase 8's Definition of Done: "audit logging and rate-limited/draft-then-
confirm sending are live and tested." This file exercises the full,
real, wired-together path (agent -> gateway -> broker -> MCP server),
same end-to-end style `test_phase6_agents.py` used for Planner ->
Coding/Research - not fakes standing in for the agent's own logic.
"""
from __future__ import annotations

import httpx
import pytest

from jarvis.agents.communication import CommunicationAgent
from jarvis.mcp.gateway.gateway import MCPGateway, ToolExecutionError
from jarvis.mcp.servers.email_server import EmailMCPServer, GmailProvider
from jarvis.mcp.servers.messaging_server import MessagingMCPServer, SlackProvider
from jarvis.security.confirmation_queue import ConfirmationQueue
from jarvis.security.permission_broker import PermissionBroker, PermissionDenied, Scope


class FakeEmailTransport:
    def __init__(self):
        self.draft_calls = 0
        self.send_calls = 0

    async def post(self, url, *, headers, json):
        if url.endswith("/drafts"):
            self.draft_calls += 1
            return httpx.Response(200, json={"id": f"draft-{self.draft_calls}"}, request=httpx.Request("POST", url))
        if url.endswith("/drafts/send"):
            self.send_calls += 1
            return httpx.Response(200, json={"id": f"msg-{self.send_calls}"}, request=httpx.Request("POST", url))
        raise AssertionError(f"unexpected URL {url}")


class FakeSlackTransport:
    def __init__(self):
        self.calls = 0

    async def post(self, url, *, headers, json):
        self.calls += 1
        return httpx.Response(200, json={"ok": True, "ts": f"ts-{self.calls}"}, request=httpx.Request("POST", url))


def _build(tmp_path, *, max_sends_per_minute: int = 20) -> tuple[CommunicationAgent, MCPGateway, PermissionBroker, ConfirmationQueue]:
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(
        EmailMCPServer(
            GmailProvider(oauth_token="real-token", transport=FakeEmailTransport()),
            max_sends_per_minute=max_sends_per_minute,
        )
    )
    gateway.register_server(
        MessagingMCPServer(
            SlackProvider(bot_token="real-token", transport=FakeSlackTransport()),
            max_sends_per_minute=max_sends_per_minute,
        )
    )
    queue = ConfirmationQueue(render_path=tmp_path / "pending.html")
    agent = CommunicationAgent(
        agent_id="agent.comms", gateway=gateway, broker=broker, confirmation_queue=queue,
        auto_send_allowlist={"known@example.com", "#known-channel"},
    )
    return agent, gateway, broker, queue


@pytest.mark.asyncio
async def test_agent_declares_scopes_up_front(tmp_path):
    agent, gateway, broker, queue = _build(tmp_path)
    assert broker.check(agent.agent_id, Scope("email", "draft", "*"))
    assert broker.check(agent.agent_id, Scope("email", "send_draft", "*"))
    assert broker.check(agent.agent_id, Scope("messaging", "send", "*"))
    # No blanket access to anything else.
    assert not broker.check(agent.agent_id, Scope("filesystem", "write", "/etc"))


def test_agent_requires_a_confirmation_queue(tmp_path):
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    with pytest.raises(ValueError):
        CommunicationAgent(agent_id="agent.comms", gateway=gateway, broker=broker)


# ---------------------------------------------------------------------------
# §5.1: draft-then-confirm by default
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_new_recipient_always_requires_confirmation_even_on_allowlist(tmp_path):
    """§10.2 #3 / §5.1: 'new-recipient sends always require confirmation
    regardless of user-configured allowlists.' known@example.com is on
    the allowlist here but has never been sent to before."""
    agent, gateway, broker, queue = _build(tmp_path)

    result = await agent.compose_email("known@example.com", "Hello", "body text")
    assert result["status"] == "pending_confirmation"
    assert len(queue.list_pending()) == 1
    # The draft really was created (real Gmail draft, nothing sent).
    assert "draft_id" in result


@pytest.mark.asyncio
async def test_unknown_non_allowlisted_recipient_requires_confirmation(tmp_path):
    agent, gateway, broker, queue = _build(tmp_path)
    result = await agent.compose_email("stranger@example.com", "Hi", "body")
    assert result["status"] == "pending_confirmation"


@pytest.mark.asyncio
async def test_confirm_send_actually_sends_and_marks_recipient_known(tmp_path):
    agent, gateway, broker, queue = _build(tmp_path)

    pending = await agent.compose_email("known@example.com", "Hello", "body")
    assert "known@example.com" not in agent.known_recipients()

    result = await agent.confirm_send(pending["pending_id"])
    assert result["status"] == "sent"
    assert "message_id" in result
    assert "known@example.com" in agent.known_recipients()

    # Resolved - can't confirm the same pending action twice.
    with pytest.raises(Exception):
        await agent.confirm_send(pending["pending_id"])


@pytest.mark.asyncio
async def test_known_and_allowlisted_recipient_auto_sends_on_next_message(tmp_path):
    agent, gateway, broker, queue = _build(tmp_path)

    first = await agent.compose_email("known@example.com", "First", "body")
    await agent.confirm_send(first["pending_id"])
    assert len(queue.list_pending()) == 0

    # Second send to the same, now-known + allowlisted recipient auto-sends.
    second = await agent.compose_email("known@example.com", "Second", "body")
    assert second["status"] == "sent"
    assert len(queue.list_pending()) == 0  # never queued at all


@pytest.mark.asyncio
async def test_known_but_not_allowlisted_recipient_still_requires_confirmation(tmp_path):
    agent, gateway, broker, queue = _build(tmp_path)

    first = await agent.compose_email("other@example.com", "First", "body")
    await agent.confirm_send(first["pending_id"])
    assert "other@example.com" in agent.known_recipients()

    # Known now, but never added to the allowlist - still must confirm.
    second = await agent.compose_email("other@example.com", "Second", "body")
    assert second["status"] == "pending_confirmation"


@pytest.mark.asyncio
async def test_reject_send_never_sends_and_never_marks_known(tmp_path):
    agent, gateway, broker, queue = _build(tmp_path)

    pending = await agent.compose_email("someone@example.com", "Oops", "wrong body")
    agent.reject_send(pending["pending_id"], note="wrong content")

    assert "someone@example.com" not in agent.known_recipients()
    with pytest.raises(Exception):
        await agent.confirm_send(pending["pending_id"])


# ---------------------------------------------------------------------------
# Messaging (Slack) - same draft-then-confirm shape, no server-side draft
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_new_channel_requires_confirmation_then_auto_sends_once_known(tmp_path):
    agent, gateway, broker, queue = _build(tmp_path)

    first = await agent.send_message("#known-channel", "hello team")
    assert first["status"] == "pending_confirmation"

    await agent.confirm_send(first["pending_id"])
    assert "#known-channel" in agent.known_recipients()

    second = await agent.send_message("#known-channel", "again")
    assert second["status"] == "sent"


# ---------------------------------------------------------------------------
# §10.5: audit logging captures the whole flow
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audit_log_captures_draft_and_confirmed_send(tmp_path):
    agent, gateway, broker, queue = _build(tmp_path)

    pending = await agent.compose_email("audit@example.com", "Subject", "Body")
    await agent.confirm_send(pending["pending_id"])

    log = gateway.call_log()
    domains_actions = [(r.domain, r.action) for r in log]
    assert ("email", "draft") in domains_actions
    assert ("email", "send_draft") in domains_actions
    assert all(r.allowed for r in log)
    assert all(r.error is None for r in log)


@pytest.mark.asyncio
async def test_out_of_scope_action_is_denied_and_audited(tmp_path):
    agent, gateway, broker, queue = _build(tmp_path)
    # The agent itself never calls this, but prove the broker still denies
    # anything outside the agent's declared scopes (§10.1) - no blanket
    # access even for its own gateway calls.
    with pytest.raises(PermissionDenied):
        await gateway.call(agent.agent_id, domain="filesystem", action="write", resource="/etc/passwd")
    log = gateway.call_log()
    assert log[-1].allowed is False


# ---------------------------------------------------------------------------
# §10.2 #3: rate-limited sends, enforced end-to-end through the agent
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rate_limit_enforced_even_for_confirmed_sends(tmp_path):
    agent, gateway, broker, queue = _build(tmp_path, max_sends_per_minute=3)

    pendings = []
    for i in range(5):
        result = await agent.compose_email(f"user{i}@example.com", "s", "b")
        pendings.append(result["pending_id"])

    sent = 0
    denied = 0
    for pending_id in pendings:
        try:
            await agent.confirm_send(pending_id)
            sent += 1
        except ToolExecutionError as exc:
            assert "rate limit exceeded" in str(exc)
            denied += 1

    assert sent == 3
    assert denied == 2
