"""
Phase 23 (§25): Email triage automation, built on the existing
Communication Agent / Phase 8 `EmailMCPServer`.

Definition of Done this file proves: a forced-failure test on the
classification call (model unavailable) produces a typed error and an
unlabeled-but-still-delivered message - never a silently mis-tagged or
dropped email.
"""
from __future__ import annotations

import httpx
import pytest

from jarvis.agents.communication import CommunicationAgent
from jarvis.mcp.gateway.gateway import MCPGateway
from jarvis.mcp.servers.email_server import EmailMCPServer, GmailProvider
from jarvis.rag.mlm.local_provider import LocalMLMProvider
from jarvis.rag.mlm.router import MLMRouter
from jarvis.security.confirmation_queue import ConfirmationQueue
from jarvis.security.permission_broker import PermissionBroker


class FakeTransport:
    """Serves canned responses keyed by URL suffix - enough to drive the
    two-step Gmail list->get(metadata) flow deterministically."""

    def __init__(self, list_response: httpx.Response, detail_responses: dict[str, httpx.Response]):
        self._list_response = list_response
        self._detail_responses = detail_responses
        self.calls = 0

    async def get(self, url, *, headers, params):
        self.calls += 1
        if url.endswith("/messages"):
            return self._list_response
        msg_id = url.rsplit("/", 1)[-1]
        return self._detail_responses[msg_id]

    async def post(self, url, *, headers, json):  # pragma: no cover - unused here
        raise AssertionError("triage/list_incoming should never POST")


def _list_response(ids: list[str]) -> httpx.Response:
    return httpx.Response(
        200,
        json={"messages": [{"id": i, "threadId": f"t-{i}"} for i in ids]},
        request=httpx.Request("GET", "https://x"),
    )


def _detail_response(msg_id: str, *, sender: str, subject: str, snippet: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": msg_id,
            "threadId": f"t-{msg_id}",
            "snippet": snippet,
            "payload": {"headers": [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}]},
        },
        request=httpx.Request("GET", "https://x"),
    )


def _make_provider(transport: FakeTransport) -> GmailProvider:
    return GmailProvider(oauth_token="real-token", transport=transport)


@pytest.mark.asyncio
async def test_list_incoming_fetches_real_messages():
    transport = FakeTransport(
        _list_response(["m1"]),
        {"m1": _detail_response("m1", sender="a@example.com", subject="Hi", snippet="hello there")},
    )
    server = EmailMCPServer(provider=_make_provider(transport))
    result = await server.call("list_incoming", "*", max_results=5)
    assert result == [
        {"id": "m1", "thread_id": "t-m1", "from": "a@example.com", "subject": "Hi", "snippet": "hello there"}
    ]
    assert transport.calls == 2  # one list call + one detail call


@pytest.mark.asyncio
async def test_triage_labels_messages_when_mlm_router_healthy():
    transport = FakeTransport(
        _list_response(["m1"]),
        {
            "m1": _detail_response(
                "m1", sender="boss@example.com", subject="URGENT deadline", snippet="Need this today. Thanks."
            )
        },
    )
    router = MLMRouter()
    router.register(LocalMLMProvider(), is_default=True)
    server = EmailMCPServer(provider=_make_provider(transport), mlm_router=router)

    results = await server.call("triage", "*")
    assert len(results) == 1
    msg = results[0]
    assert msg["id"] == "m1"
    assert msg["triage_error"] is None
    assert msg["urgency"] in {"urgent", "normal", "low"}
    assert isinstance(msg["spam"], bool)
    assert "URGENT deadline" in msg["summary"]


@pytest.mark.asyncio
async def test_triage_with_no_mlm_router_leaves_message_unlabeled_but_delivered():
    transport = FakeTransport(
        _list_response(["m1"]),
        {"m1": _detail_response("m1", sender="a@example.com", subject="Hi", snippet="hello")},
    )
    server = EmailMCPServer(provider=_make_provider(transport), mlm_router=None)

    results = await server.call("triage", "*")
    assert len(results) == 1
    msg = results[0]
    # message is still delivered in full, never dropped
    assert msg["id"] == "m1"
    assert msg["from"] == "a@example.com"
    assert msg["subject"] == "Hi"
    # but unlabeled, with a typed explanation
    assert msg["urgency"] is None
    assert msg["spam"] is None
    assert msg["triage_error"]


@pytest.mark.asyncio
async def test_triage_classification_model_unavailable_still_delivers_message():
    transport = FakeTransport(
        _list_response(["m1", "m2"]),
        {
            "m1": _detail_response("m1", sender="a@example.com", subject="Hi", snippet="hello"),
            "m2": _detail_response("m2", sender="b@example.com", subject="Yo", snippet="sup"),
        },
    )
    # An MLMRouter with no providers registered at all is the genuine
    # "model unavailable" case - no cloud tier, no local fallback either.
    router = MLMRouter()
    server = EmailMCPServer(provider=_make_provider(transport), mlm_router=router)

    results = await server.call("triage", "*")
    # both messages are still returned - a classifier outage never drops mail
    assert [m["id"] for m in results] == ["m1", "m2"]
    for msg in results:
        assert msg["urgency"] is None
        assert msg["spam"] is None
        assert msg["triage_error"]  # typed, non-empty explanation
        assert msg["subject"]  # original content untouched


@pytest.mark.asyncio
async def test_triage_never_sends_anything(monkeypatch):
    """Triage is read-only per this phase's scope - it must never touch
    the send/draft breakers or the send-rate-limiter."""
    transport = FakeTransport(
        _list_response(["m1"]),
        {"m1": _detail_response("m1", sender="a@example.com", subject="Hi", snippet="hello")},
    )
    router = MLMRouter()
    router.register(LocalMLMProvider(), is_default=True)
    server = EmailMCPServer(provider=_make_provider(transport), mlm_router=router)

    async def _boom(*args, **kwargs):
        raise AssertionError("triage must never call send/draft")

    monkeypatch.setattr(server._provider, "create_draft", _boom)
    monkeypatch.setattr(server._provider, "send_message", _boom)
    await server.call("triage", "*")


# ---------------------------------------------------------------------------
# Reply-draft generation reuses the existing draft-then-confirm path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_draft_reply_reuses_existing_confirm_path(tmp_path):
    class DraftOnlyTransport:
        async def post(self, url, *, headers, json):
            return httpx.Response(200, json={"id": "draft-99"}, request=httpx.Request("POST", "https://x"))

        async def get(self, url, *, headers, params):  # pragma: no cover - unused here
            raise AssertionError("draft_reply should never list incoming mail")

    provider = GmailProvider(oauth_token="real-token", transport=DraftOnlyTransport())
    server = EmailMCPServer(provider=provider)

    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(server)

    agent = CommunicationAgent(
        agent_id="agent.comms", gateway=gateway, broker=broker,
        confirmation_queue=ConfirmationQueue(render_path=tmp_path / "pending.html"),
    )

    result = await agent.draft_reply("a@example.com", "Original subject", "Sure, sounds good.")
    assert result["status"] == "pending_confirmation"
    assert result["draft_id"] == "draft-99"
