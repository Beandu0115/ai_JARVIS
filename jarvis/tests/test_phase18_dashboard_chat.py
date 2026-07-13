"""
Phase 18 (Master Prompt §18) - the primary-UI-surface decision, exercised
end to end: the local web dashboard's chat panel (`/chat`) is a thin HTTP
shim over the already-tested `ConversationLoop` (Phase 13, §22.2) - no new
routing/model logic lives here, only wiring + rendering, per this
codebase's own "don't duplicate already-bulletproofed logic" rule (§0.12
applied to a UI surface instead of a persistence layer).

Uses the same fake `ModelRouter`/`FastResponseAgent` convention as
`test_phase13_conversation_loop.py` rather than a live model call.
"""
from __future__ import annotations

import http.client
import json
from dataclasses import dataclass

from jarvis.boot.conversation import ConversationLoop
from jarvis.security.confirmation_queue import ConfirmationQueue
from jarvis.security.input_indicator import InputControlIndicator
from jarvis.security.kill_switch import KillSwitch
from jarvis.security.permission_broker import PermissionBroker
from jarvis.ui.dashboard import render_dashboard
from jarvis.ui.server import JarvisUIServer


@dataclass
class _FakeModelResponse:
    text: str
    degraded: bool = False


class _FakeModelRouter:
    def __init__(self, reply: str = "a model reply"):
        self.reply = reply
        self.calls: list[str] = []

    async def route(self, prompt: str, **kwargs):
        self.calls.append(prompt)
        return _FakeModelResponse(text=self.reply)


def _components(tmp_path):
    return {
        "confirmation_queue": ConfirmationQueue(render_path=tmp_path / "pending.html"),
        "input_indicator": InputControlIndicator(render_path=tmp_path / "indicator.html"),
        "kill_switch": KillSwitch(),
        "permission_broker": PermissionBroker(),
        "mcp_gateway": None,
    }


def _post_json(srv, path, payload):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    try:
        body = json.dumps(payload).encode("utf-8")
        conn.request("POST", path, body=body, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, json.loads(data) if data else {}
    finally:
        conn.close()


def _get(srv, path):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read().decode("utf-8")
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# render_dashboard: the panel is omitted entirely when no ConversationLoop
# is wired in (§0.10's rule, same treatment as the Memory/Skills section)
# ---------------------------------------------------------------------------

def test_chat_panel_omitted_when_not_configured(tmp_path):
    html = render_dashboard(**_components(tmp_path), chat_enabled=False)
    assert "Conversation loop not configured" in html
    assert "chat-form" not in html


def test_chat_panel_rendered_when_configured(tmp_path):
    html = render_dashboard(**_components(tmp_path), chat_enabled=True, auth_token="tok123")
    assert "chat-form" in html
    assert "chat-log" in html
    # the token is carried into the client-side fetch() call so the panel
    # keeps working once dashboard auth is turned on (§22.9's existing rule
    # applied to the new endpoint)
    assert "tok123" in html


def test_auto_refresh_disabled_once_chat_is_live(tmp_path):
    """A forced page reload every 5s would wipe an in-progress chat out
    from under the person typing - so the meta-refresh this dashboard has
    used since Phase 11 is turned off exactly when (and only when) a real
    chat panel replaces it."""
    without_chat = render_dashboard(**_components(tmp_path), chat_enabled=False)
    with_chat = render_dashboard(**_components(tmp_path), chat_enabled=True)
    assert "http-equiv='refresh'" in without_chat
    assert "http-equiv='refresh'" not in with_chat


# ---------------------------------------------------------------------------
# JarvisUIServer /chat endpoint (integration)
# ---------------------------------------------------------------------------

def test_chat_endpoint_missing_when_no_conversation_loop(tmp_path):
    srv = JarvisUIServer(**_components(tmp_path))
    srv.start()
    try:
        status, payload = _post_json(srv, "/chat", {"message": "hi"})
        assert status == 404
        assert "error" in payload
    finally:
        srv.stop()


def test_chat_endpoint_routes_through_the_real_conversation_loop(tmp_path):
    router = _FakeModelRouter(reply="hello there")
    loop = ConversationLoop(model_router=router)
    srv = JarvisUIServer(**_components(tmp_path), conversation=loop)
    srv.start()
    try:
        status, payload = _post_json(srv, "/chat", {"message": "hi jarvis"})
        assert status == 200
        assert payload["reply"] == "hello there"
        assert payload["handled_by"] == "model_router"
        assert router.calls  # the real loop actually called the router
    finally:
        srv.stop()


def test_chat_endpoint_requires_dashboard_token_when_configured(tmp_path):
    router = _FakeModelRouter()
    loop = ConversationLoop(model_router=router)
    srv = JarvisUIServer(**_components(tmp_path), conversation=loop, auth_token="topsecret")
    srv.start()
    try:
        # unauthorized responses reuse the existing HTML 401 path (§22.9),
        # same as every other gated endpoint in this server - not a
        # separate JSON-error convention just for /chat
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request(
            "POST", "/chat", body=json.dumps({"message": "hi"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        resp.read()
        conn.close()
        assert resp.status == 401

        status, payload = _post_json(srv, "/chat?token=topsecret", {"message": "hi"})
        assert status == 200
        assert payload["reply"]
    finally:
        srv.stop()


def test_chat_endpoint_rejects_invalid_json_body(tmp_path):
    router = _FakeModelRouter()
    loop = ConversationLoop(model_router=router)
    srv = JarvisUIServer(**_components(tmp_path), conversation=loop)
    srv.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("POST", "/chat", body=b"not json", headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        assert resp.status == 400
        conn.close()
    finally:
        srv.stop()


def test_chat_endpoint_reflects_the_dashboard_flag(tmp_path):
    """The `/` page's chat panel and the `/chat` endpoint are always in
    sync - both come from the same `server.conversation is not None` check,
    so there is no way to render a working chat box that then 404s, or
    hide the box while the endpoint quietly still works."""
    router = _FakeModelRouter()
    loop = ConversationLoop(model_router=router)
    srv = JarvisUIServer(**_components(tmp_path), conversation=loop)
    srv.start()
    try:
        status, html = _get(srv, "/")
        assert status == 200
        assert "chat-form" in html
        chat_status, _ = _post_json(srv, "/chat", {"message": "hi"})
        assert chat_status == 200
    finally:
        srv.stop()
