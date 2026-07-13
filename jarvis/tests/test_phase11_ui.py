"""
Phase 11 tests (Master Prompt §14, §13 Phase 11).

Phase 11's Definition of Done requires every interaction surface named in
§14 (confirmation UI, input-control indicator, audit/log view) to be
"implemented and tested against the agent/security behavior it's
exposing - a UI that shows a stale or fabricated version of the audit log
is its own §0.2 violation." These tests check exactly that: the dashboard
reflects real, live state, and its action endpoints mutate the real
security-layer objects rather than a UI-side copy of them.
"""
from __future__ import annotations

import http.client

import pytest

from jarvis.mcp.gateway.gateway import MCPGateway
from jarvis.security.confirmation_queue import ConfirmationQueue
from jarvis.security.input_indicator import InputControlIndicator
from jarvis.security.kill_switch import KillSwitch
from jarvis.security.permission_broker import PermissionBroker, Scope
from jarvis.ui.dashboard import render_dashboard
from jarvis.ui.server import JarvisUIServer


@pytest.fixture()
def components(tmp_path):
    return {
        "confirmation_queue": ConfirmationQueue(render_path=tmp_path / "pending.html"),
        "input_indicator": InputControlIndicator(render_path=tmp_path / "indicator.html"),
        "kill_switch": KillSwitch(),
        "permission_broker": PermissionBroker(),
        "mcp_gateway": None,
    }


@pytest.fixture()
def server(components):
    srv = JarvisUIServer(**components)
    srv.start()
    yield srv
    srv.stop()


def _request(srv: JarvisUIServer, method: str, path: str) -> tuple[int, bytes, str | None]:
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        body = resp.read()
        location = resp.getheader("Location")
        return resp.status, body, location
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# render_dashboard() - pure function, no server needed
# ---------------------------------------------------------------------------


def test_dashboard_shows_no_pending_when_queue_empty(components):
    html = render_dashboard(**components)
    assert "No actions awaiting confirmation" in html


def test_dashboard_reflects_real_pending_action(components):
    components["confirmation_queue"].submit(
        agent_id="communication_agent",
        channel="email",
        action="send_draft",
        summary="Send quarterly report to finance@example.com",
        payload={"to": "finance@example.com"},
    )
    html = render_dashboard(**components)
    assert "Send quarterly report to finance@example.com" in html
    assert "communication_agent" in html
    assert "No actions awaiting confirmation" not in html


def test_dashboard_shows_input_indicator_active_state(components):
    components["input_indicator"].activate(agent_id="vision_automation", session_id="sess-1")
    html = render_dashboard(**components)
    assert "INPUT CONTROL ACTIVE" in html
    assert "vision_automation" in html


def test_dashboard_shows_kill_switch_tripped_state(components):
    components["kill_switch"].trip(reason="test")
    html = render_dashboard(**components)
    assert "KILL SWITCH TRIPPED" in html


def test_dashboard_audit_log_reflects_real_permission_checks(components):
    broker: PermissionBroker = components["permission_broker"]
    broker.grant("coding_agent", Scope("shell", "run", "/project"))
    broker.check("coding_agent", Scope("shell", "run", "/project"))
    broker.check("coding_agent", Scope("shell", "run", "/etc"))  # denied

    html = render_dashboard(**components)
    assert "coding_agent" in html
    assert "allowed" in html
    assert "denied" in html


def test_dashboard_audit_log_includes_mcp_gateway_calls(components):
    broker: PermissionBroker = components["permission_broker"]
    gateway = MCPGateway(broker)
    broker.grant("research_agent", Scope("search", "query", "*"))

    class DummySearchServer:
        domain = "search"

        async def call(self, action, resource, **kwargs):
            return {"results": []}

    gateway.register_server(DummySearchServer())

    import asyncio

    asyncio.run(gateway.call("research_agent", "search", "query", "*"))

    components["mcp_gateway"] = gateway
    html = render_dashboard(**components)
    assert "MCP tool call" in html
    assert "research_agent" in html


def test_dashboard_is_never_stale_across_state_changes(components):
    """The same render function, called twice with no caching in between,
    must reflect the newly-changed state - not the state at construction
    time. This is the "never a stale/fabricated snapshot" requirement."""
    html_before = render_dashboard(**components)
    assert "No actions awaiting confirmation" in html_before

    components["confirmation_queue"].submit(
        agent_id="agent_x",
        channel="messaging",
        action="send_draft",
        summary="test message",
        payload={},
    )
    html_after = render_dashboard(**components)
    assert "test message" in html_after
    assert html_before != html_after


# ---------------------------------------------------------------------------
# JarvisUIServer - real HTTP requests against real objects
# ---------------------------------------------------------------------------


def test_server_get_root_serves_dashboard(server):
    status, body, _ = _request(server, "GET", "/")
    assert status == 200
    assert b"JARVIS Control Center" in body


def test_server_unknown_path_is_404(server):
    status, _, _ = _request(server, "GET", "/nope")
    assert status == 404


def test_server_approve_mutates_real_confirmation_queue(server, components):
    pending = components["confirmation_queue"].submit(
        agent_id="communication_agent",
        channel="email",
        action="send_draft",
        summary="Send invoice",
        payload={},
    )
    status, _, location = _request(server, "POST", f"/confirmations/{pending.id}/approve")
    assert status == 303
    assert location == "/"

    resolved = components["confirmation_queue"].get(pending.id)
    assert resolved.status == "approved"


def test_server_reject_mutates_real_confirmation_queue(server, components):
    pending = components["confirmation_queue"].submit(
        agent_id="communication_agent",
        channel="messaging",
        action="send_draft",
        summary="Send DM",
        payload={},
    )
    status, _, _ = _request(server, "POST", f"/confirmations/{pending.id}/reject")
    assert status == 303

    resolved = components["confirmation_queue"].get(pending.id)
    assert resolved.status == "rejected"


def test_server_approve_unknown_id_is_404_not_silent(server):
    status, body, _ = _request(server, "POST", "/confirmations/does-not-exist/approve")
    assert status == 404
    assert b"No such pending action" in body


def test_server_approve_already_resolved_is_409_not_silent(server, components):
    pending = components["confirmation_queue"].submit(
        agent_id="a", channel="email", action="send_draft", summary="s", payload={}
    )
    components["confirmation_queue"].approve(pending.id)

    status, body, _ = _request(server, "POST", f"/confirmations/{pending.id}/approve")
    assert status == 409
    assert b"Already resolved" in body


def test_server_kill_switch_trip_and_reset_mutate_real_switch(server, components):
    kill_switch: KillSwitch = components["kill_switch"]
    assert not kill_switch.is_tripped()

    status, _, location = _request(server, "POST", "/kill-switch/trip")
    assert status == 303
    assert location == "/"
    assert kill_switch.is_tripped()

    status, _, _ = _request(server, "POST", "/kill-switch/reset")
    assert status == 303
    assert not kill_switch.is_tripped()


def test_server_dashboard_after_action_shows_new_state(server, components):
    pending = components["confirmation_queue"].submit(
        agent_id="communication_agent",
        channel="email",
        action="send_draft",
        summary="Send report",
        payload={},
    )
    _request(server, "POST", f"/confirmations/{pending.id}/approve")

    status, body, _ = _request(server, "GET", "/")
    assert status == 200
    # Approved actions are resolved, not pending - they must drop off the
    # pending list on the very next render, not linger as a stale entry.
    assert b"Send report" not in body
    assert b"No actions awaiting confirmation" in body
