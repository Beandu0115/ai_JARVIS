"""
Phase 29 (§25) - dashboard/server wiring for the theme toggle. Same "thin
HTTP shim over an already-tested store" shape `test_phase18_dashboard_chat.py`
already established for the chat panel.
"""
from __future__ import annotations

import http.client

from jarvis.security.confirmation_queue import ConfirmationQueue
from jarvis.security.input_indicator import InputControlIndicator
from jarvis.security.kill_switch import KillSwitch
from jarvis.security.permission_broker import PermissionBroker
from jarvis.ui.dashboard import render_dashboard
from jarvis.ui.preferences import UIPreferencesStore
from jarvis.ui.server import JarvisUIServer


def _components(tmp_path):
    return {
        "confirmation_queue": ConfirmationQueue(render_path=tmp_path / "pending.html"),
        "input_indicator": InputControlIndicator(render_path=tmp_path / "indicator.html"),
        "kill_switch": KillSwitch(),
        "permission_broker": PermissionBroker(),
        "mcp_gateway": None,
    }


def _post_form(srv, path, form: dict[str, str]):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    try:
        body = "&".join(f"{k}={v}" for k, v in form.items()).encode("utf-8")
        conn.request(
            "POST", path, body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        resp = conn.getresponse()
        resp.read()
        return resp.status, resp.getheader("Location")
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


def test_render_dashboard_defaults_to_system_theme(tmp_path):
    html = render_dashboard(**_components(tmp_path))
    assert "data-theme='system'" in html


def test_render_dashboard_reflects_explicit_theme(tmp_path):
    html = render_dashboard(**_components(tmp_path), theme="dark")
    assert "data-theme='dark'" in html
    assert "<option value='dark' selected>Dark</option>" in html


def test_theme_endpoint_missing_when_no_preferences_store(tmp_path):
    srv = JarvisUIServer(**_components(tmp_path))
    srv.start()
    try:
        status, _ = _post_form(srv, "/preferences/theme", {"theme": "dark"})
        assert status == 404
    finally:
        srv.stop()


def test_posting_a_theme_persists_and_is_reflected_on_next_render(tmp_path):
    preferences = UIPreferencesStore(path=tmp_path / "prefs.json")
    srv = JarvisUIServer(**_components(tmp_path), preferences=preferences)
    srv.start()
    try:
        status, location = _post_form(srv, "/preferences/theme", {"theme": "dark"})
        assert status == 303
        assert location == "/"

        assert preferences.theme == "dark"

        status, html = _get(srv, "/")
        assert status == 200
        assert "data-theme='dark'" in html
    finally:
        srv.stop()


def test_posting_an_invalid_theme_is_rejected_and_does_not_change_state(tmp_path):
    preferences = UIPreferencesStore(path=tmp_path / "prefs.json")
    srv = JarvisUIServer(**_components(tmp_path), preferences=preferences)
    srv.start()
    try:
        status, _ = _post_form(srv, "/preferences/theme", {"theme": "neon-pink"})
        assert status == 400
        assert preferences.theme == "system"
    finally:
        srv.stop()


def test_theme_persists_across_a_fresh_preferences_store_reload(tmp_path):
    path = tmp_path / "prefs.json"
    preferences = UIPreferencesStore(path=path)
    srv = JarvisUIServer(**_components(tmp_path), preferences=preferences)
    srv.start()
    try:
        _post_form(srv, "/preferences/theme", {"theme": "light"})
    finally:
        srv.stop()

    reloaded = UIPreferencesStore(path=path)
    assert reloaded.theme == "light"
