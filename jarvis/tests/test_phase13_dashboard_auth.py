"""
Phase 13 (Master Prompt §22.9) - dashboard auth tests: `DashboardAuth`
directly, plus the `JarvisUIServer` HTTP behavior when `auth_token` is
set vs. left at its default `None` (the historical, still-supported
unauthenticated-localhost behavior every Phase 11/12 test already
depends on).
"""
from __future__ import annotations

import http.client


from jarvis.security.confirmation_queue import ConfirmationQueue
from jarvis.security.dashboard_auth import DashboardAuth, generate_token
from jarvis.security.input_indicator import InputControlIndicator
from jarvis.security.kill_switch import KillSwitch
from jarvis.security.permission_broker import PermissionBroker
from jarvis.ui.server import JarvisUIServer


# ---------------------------------------------------------------------------
# DashboardAuth (unit)
# ---------------------------------------------------------------------------

def test_auth_disabled_when_token_is_none():
    auth = DashboardAuth(None)
    assert not auth.enabled
    assert auth.is_authorized(header=None, query_token=None)


def test_auth_rejects_missing_credentials_when_enabled():
    auth = DashboardAuth("secret-token")
    assert auth.enabled
    assert not auth.is_authorized(header=None, query_token=None)


def test_auth_accepts_matching_query_token():
    auth = DashboardAuth("secret-token")
    assert auth.is_authorized(header=None, query_token="secret-token")


def test_auth_accepts_matching_bearer_header():
    auth = DashboardAuth("secret-token")
    assert auth.is_authorized(header="Bearer secret-token", query_token=None)


def test_auth_rejects_wrong_token():
    auth = DashboardAuth("secret-token")
    assert not auth.is_authorized(header=None, query_token="wrong")


def test_generate_token_is_reasonably_long_and_unique():
    a, b = generate_token(), generate_token()
    assert a != b
    assert len(a) > 30


# ---------------------------------------------------------------------------
# JarvisUIServer + auth (integration)
# ---------------------------------------------------------------------------

def _components(tmp_path):
    return {
        "confirmation_queue": ConfirmationQueue(render_path=tmp_path / "pending.html"),
        "input_indicator": InputControlIndicator(render_path=tmp_path / "indicator.html"),
        "kill_switch": KillSwitch(),
        "permission_broker": PermissionBroker(),
        "mcp_gateway": None,
    }


def _get(srv, path):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        resp.read()
        return resp.status
    finally:
        conn.close()


def test_dashboard_unauthenticated_by_default(tmp_path):
    srv = JarvisUIServer(**_components(tmp_path))
    srv.start()
    try:
        assert _get(srv, "/") == 200
    finally:
        srv.stop()


def test_dashboard_requires_token_when_configured(tmp_path):
    srv = JarvisUIServer(**_components(tmp_path), auth_token="topsecret")
    srv.start()
    try:
        assert _get(srv, "/") == 401
        assert _get(srv, "/?token=topsecret") == 200
        assert _get(srv, "/?token=wrong") == 401
    finally:
        srv.stop()


def test_healthz_and_metrics_never_require_auth(tmp_path):
    srv = JarvisUIServer(**_components(tmp_path), auth_token="topsecret")
    srv.start()
    try:
        assert _get(srv, "/healthz") == 200
        assert _get(srv, "/metrics") == 200
    finally:
        srv.stop()


def test_rendered_dashboard_embeds_token_in_form_actions(tmp_path):
    from jarvis.ui.dashboard import render_dashboard

    html = render_dashboard(**_components(tmp_path), auth_token="topsecret")
    assert "token=topsecret" in html
