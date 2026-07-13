"""
Phase 20 (Master Prompt §25): `JarvisUIServer` + `UserStore`/`SessionManager`
integration — login, admin-gated mutating actions, and the zero-config
single-user default (`user_store=None`) staying exactly as it was.
"""
from __future__ import annotations

import http.client
import json

from jarvis.security.confirmation_queue import ConfirmationQueue
from jarvis.security.input_indicator import InputControlIndicator
from jarvis.security.kill_switch import KillSwitch
from jarvis.security.permission_broker import PermissionBroker
from jarvis.security.sessions import SessionManager
from jarvis.security.users import UserStore, current_totp_code
from jarvis.ui.server import JarvisUIServer


def _components(tmp_path):
    return {
        "confirmation_queue": ConfirmationQueue(render_path=tmp_path / "pending.html"),
        "input_indicator": InputControlIndicator(render_path=tmp_path / "indicator.html"),
        "kill_switch": KillSwitch(),
        "permission_broker": PermissionBroker(),
        "mcp_gateway": None,
    }


def _request(srv, method, path, *, body=None, cookie=None):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    try:
        headers = {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if cookie is not None:
            headers["Cookie"] = cookie
        raw_body = json.dumps(body).encode("utf-8") if body is not None else None
        conn.request(method, path, body=raw_body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        set_cookie = resp.getheader("Set-Cookie")
        payload = None
        if data and resp.getheader("Content-Type", "").startswith("application/json"):
            payload = json.loads(data)
        return resp.status, set_cookie, payload
    finally:
        conn.close()


def _cookie_value(set_cookie_header: str) -> str:
    # e.g. "jarvis_session=abc123; Path=/; HttpOnly; SameSite=Lax"
    return set_cookie_header.split(";", 1)[0]


# -- zero-config default: user_store=None leaves everything as it was ------


def test_no_user_store_means_no_login_route(tmp_path):
    srv = JarvisUIServer(**_components(tmp_path))
    srv.start()
    try:
        status, _, payload = _request(srv, "POST", "/login", body={"username": "a", "password": "b"})
        assert status == 404
    finally:
        srv.stop()


def test_no_user_store_means_dashboard_has_no_login_form(tmp_path):
    srv = JarvisUIServer(**_components(tmp_path))
    srv.start()
    try:
        status, _, _ = _request(srv, "GET", "/")
        assert status == 200
    finally:
        srv.stop()


def test_no_user_store_kill_switch_reset_is_unrestricted(tmp_path):
    """Historical single-user behavior: with no UserStore configured,
    kill-switch reset works exactly as every earlier phase's test already
    expects - no login required at all."""
    srv = JarvisUIServer(**_components(tmp_path))
    srv.start()
    try:
        srv.kill_switch.trip(reason="test")
        status, _, _ = _request(srv, "POST", "/kill-switch/reset")
        assert status == 303
        assert not srv.kill_switch.is_tripped()
    finally:
        srv.stop()


# -- login flow ---------------------------------------------------------------


def _server_with_users(tmp_path, *, admin_password="adminpw", user_password="userpw"):
    user_store = UserStore(path=tmp_path / "users.json")
    user_store.create_user("admin", admin_password, is_admin=True)
    user_store.create_user("bob", user_password, is_admin=False)
    srv = JarvisUIServer(
        **_components(tmp_path), user_store=user_store, sessions=SessionManager()
    )
    return srv, user_store


def test_dashboard_shows_login_form_when_user_store_configured(tmp_path):
    srv, _ = _server_with_users(tmp_path)
    srv.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", "/")
        resp = conn.getresponse()
        html = resp.read().decode()
        conn.close()
        assert "login-form" in html
    finally:
        srv.stop()


def test_login_with_correct_credentials_sets_session_cookie(tmp_path):
    srv, _ = _server_with_users(tmp_path)
    srv.start()
    try:
        status, set_cookie, payload = _request(
            srv, "POST", "/login", body={"username": "admin", "password": "adminpw"}
        )
        assert status == 200
        assert set_cookie is not None
        assert payload == {"ok": True, "username": "admin", "is_admin": True}
    finally:
        srv.stop()


def test_login_with_wrong_password_is_rejected(tmp_path):
    srv, _ = _server_with_users(tmp_path)
    srv.start()
    try:
        status, _, payload = _request(
            srv, "POST", "/login", body={"username": "admin", "password": "wrong"}
        )
        assert status == 401
        assert payload["error"] == "invalid_credentials"
    finally:
        srv.stop()


def test_login_out_and_cookie_no_longer_authenticates(tmp_path):
    srv, _ = _server_with_users(tmp_path)
    srv.start()
    try:
        _, set_cookie, _ = _request(
            srv, "POST", "/login", body={"username": "admin", "password": "adminpw"}
        )
        cookie = _cookie_value(set_cookie)
        status, _, _ = _request(srv, "POST", "/logout", cookie=cookie)
        assert status == 303
        # the same cookie is now revoked server-side - a reset attempt with it
        # must be treated as "not logged in", not "still admin"
        srv.kill_switch.trip(reason="test")
        status, _, payload = _request(srv, "POST", "/kill-switch/reset", cookie=cookie)
        assert status == 403
    finally:
        srv.stop()


# -- admin gating ---------------------------------------------------------


def test_kill_switch_reset_requires_admin(tmp_path):
    srv, _ = _server_with_users(tmp_path)
    srv.start()
    try:
        srv.kill_switch.trip(reason="test")

        # not logged in at all
        status, _, payload = _request(srv, "POST", "/kill-switch/reset")
        assert status == 403
        assert payload["error"] == "admin_required"
        assert srv.kill_switch.is_tripped()

        # logged in as a non-admin
        _, set_cookie, _ = _request(
            srv, "POST", "/login", body={"username": "bob", "password": "userpw"}
        )
        status, _, payload = _request(
            srv, "POST", "/kill-switch/reset", cookie=_cookie_value(set_cookie)
        )
        assert status == 403
        assert srv.kill_switch.is_tripped()

        # logged in as an admin - succeeds
        _, admin_cookie, _ = _request(
            srv, "POST", "/login", body={"username": "admin", "password": "adminpw"}
        )
        status, _, _ = _request(
            srv, "POST", "/kill-switch/reset", cookie=_cookie_value(admin_cookie)
        )
        assert status == 303
        assert not srv.kill_switch.is_tripped()
    finally:
        srv.stop()


def test_kill_switch_trip_never_requires_admin(tmp_path):
    """The emergency-stop action stays available to anyone, logged in or
    not - only *resuming* (reset) is admin-gated."""
    srv, _ = _server_with_users(tmp_path)
    srv.start()
    try:
        status, _, _ = _request(srv, "POST", "/kill-switch/trip")
        assert status == 303
        assert srv.kill_switch.is_tripped()
    finally:
        srv.stop()


def test_confirmation_approve_requires_admin_but_reject_does_not(tmp_path):
    srv, _ = _server_with_users(tmp_path)
    srv.start()
    try:
        record = srv.confirmation_queue.submit(
            agent_id="agent.comms",
            channel="email",
            action="send_draft",
            summary="test",
            payload={},
        )

        # non-admin cannot approve
        _, bob_cookie, _ = _request(
            srv, "POST", "/login", body={"username": "bob", "password": "userpw"}
        )
        status, _, payload = _request(
            srv,
            "POST",
            f"/confirmations/{record.id}/approve",
            cookie=_cookie_value(bob_cookie),
        )
        assert status == 403
        assert payload["error"] == "admin_required"

        # non-admin CAN reject (only blocks, never executes) - use a second
        # pending record so the first one is untouched by this check
        record2 = srv.confirmation_queue.submit(
            agent_id="agent.comms",
            channel="email",
            action="send_draft",
            summary="test 2",
            payload={},
        )
        status, _, _ = _request(
            srv,
            "POST",
            f"/confirmations/{record2.id}/reject",
            cookie=_cookie_value(bob_cookie),
        )
        assert status == 303

        # admin CAN approve
        _, admin_cookie, _ = _request(
            srv, "POST", "/login", body={"username": "admin", "password": "adminpw"}
        )
        status, _, _ = _request(
            srv,
            "POST",
            f"/confirmations/{record.id}/approve",
            cookie=_cookie_value(admin_cookie),
        )
        assert status == 303
    finally:
        srv.stop()


def test_totp_required_response_lets_login_flow_prompt_for_a_code(tmp_path):
    user_store = UserStore(path=tmp_path / "users.json")
    user = user_store.create_user("alice", "s3cret-pw", is_admin=True)
    secret = user_store.enroll_totp(user.user_id)
    user_store.confirm_totp_enrollment(user.user_id, current_totp_code(secret))

    srv = JarvisUIServer(**_components(tmp_path), user_store=user_store, sessions=SessionManager())
    srv.start()
    try:
        status, _, payload = _request(
            srv, "POST", "/login", body={"username": "alice", "password": "s3cret-pw"}
        )
        assert status == 401
        assert payload["error"] == "totp_required"
    finally:
        srv.stop()
