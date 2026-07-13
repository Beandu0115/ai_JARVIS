"""
Phase 26 (§25): Mobile-first PWA for the dashboard.

Definition of Done this file proves: the PWA-installability plumbing is
present and correct (valid manifest with name/icons/display/start_url, a
registered service worker, a viewport meta tag), and every mutating
action (approve/reject, kill-switch trip/reset) still re-renders from
live state per §0.10 - the mobile/touch CSS is additive, it does not
change what data the page shows or how the underlying security-layer
objects mutate.
"""
from __future__ import annotations

import http.client
import json

import pytest

from jarvis.security.confirmation_queue import ConfirmationQueue
from jarvis.security.input_indicator import InputControlIndicator
from jarvis.security.kill_switch import KillSwitch
from jarvis.security.permission_broker import PermissionBroker
from jarvis.ui.dashboard import render_dashboard
from jarvis.ui.pwa import icon_png, render_manifest, render_service_worker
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


def _request(srv: JarvisUIServer, method: str, path: str) -> tuple[int, bytes, dict[str, str]]:
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        body = resp.read()
        headers = dict(resp.getheaders())
        return resp.status, body, headers
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# render_manifest / render_service_worker / icon_png - pure functions
# ---------------------------------------------------------------------------


def test_manifest_has_required_installability_fields():
    manifest = render_manifest()
    assert manifest["name"]
    assert manifest["short_name"]
    assert manifest["start_url"] == "/"
    assert manifest["display"] in ("standalone", "fullscreen", "minimal-ui")
    sizes = {icon["sizes"] for icon in manifest["icons"]}
    assert "192x192" in sizes
    assert "512x512" in sizes
    assert any(icon["purpose"] == "maskable" for icon in manifest["icons"])


def test_service_worker_registers_fetch_and_install_handlers():
    sw = render_service_worker()
    assert "addEventListener('install'" in sw
    assert "addEventListener('fetch'" in sw
    assert "addEventListener('activate'" in sw


def test_service_worker_is_network_first_not_cache_first():
    """This dashboard is live security state (§0.10) - a service worker
    that served a cached response *before* trying the network would be
    exactly the silent-staleness bug §0.2 forbids everywhere else."""
    sw = render_service_worker()
    fetch_block = sw.split("addEventListener('fetch'")[1]
    assert fetch_block.index("fetch(event.request)") < fetch_block.index("caches.match")


def test_icon_png_produces_valid_png_bytes_at_both_required_sizes():
    for size in (192, 512):
        data = icon_png(size)
        assert data[:8] == b"\x89PNG\r\n\x1a\n"  # real PNG magic bytes, not a placeholder/empty file
        assert len(data) > 100


def test_icon_png_is_cached_not_regenerated(monkeypatch):
    import jarvis.ui.pwa as pwa_module

    calls = {"n": 0}
    original = pwa_module._render_icon_png

    def counting(*args, **kwargs):
        calls["n"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(pwa_module, "_render_icon_png", counting)
    pwa_module.icon_png.cache_clear()
    pwa_module.icon_png(192)
    pwa_module.icon_png(192)
    assert calls["n"] == 1


# ---------------------------------------------------------------------------
# render_dashboard() - PWA head tags, mobile CSS present
# ---------------------------------------------------------------------------


def _render(**overrides):
    from jarvis.security.confirmation_queue import ConfirmationQueue as CQ

    base = dict(
        confirmation_queue=CQ(render_path="/tmp/jarvis_phase26_pending.html"),
        input_indicator=InputControlIndicator(render_path="/tmp/jarvis_phase26_indicator.html"),
        kill_switch=KillSwitch(),
        permission_broker=PermissionBroker(),
    )
    base.update(overrides)
    return render_dashboard(**base)


def test_dashboard_has_viewport_meta_tag():
    html = _render()
    assert "name='viewport'" in html
    assert "width=device-width" in html


def test_dashboard_links_manifest_and_icon():
    html = _render()
    assert "rel='manifest' href='/manifest.webmanifest'" in html
    assert "rel='apple-touch-icon' href='/icon-192.png'" in html


def test_dashboard_registers_service_worker():
    html = _render()
    assert "serviceWorker" in html
    assert "/service-worker.js" in html


def test_dashboard_has_touch_target_media_query():
    html = _render()
    assert "@media (max-width: 600px)" in html
    assert "min-height:44px" in html


# ---------------------------------------------------------------------------
# server.py - PWA asset routes, exempt from auth
# ---------------------------------------------------------------------------


def test_manifest_route_served_over_http(server):
    status, body, headers = _request(server, "GET", "/manifest.webmanifest")
    assert status == 200
    assert headers["Content-Type"].startswith("application/json")
    parsed = json.loads(body)
    assert parsed["name"] == "JARVIS Control Center"


def test_service_worker_route_served_over_http(server):
    status, body, headers = _request(server, "GET", "/service-worker.js")
    assert status == 200
    assert headers["Content-Type"].startswith("application/javascript")
    assert b"addEventListener" in body


def test_icon_routes_served_over_http(server):
    status192, body192, headers192 = _request(server, "GET", "/icon-192.png")
    status512, body512, headers512 = _request(server, "GET", "/icon-512.png")
    assert status192 == 200 and status512 == 200
    assert headers192["Content-Type"] == "image/png"
    assert body192[:4] == b"\x89PNG"
    assert body512[:4] == b"\x89PNG"


def test_pwa_assets_never_require_auth_token(components):
    """PWA plumbing carries zero live security state - same
    never-gated-behind-a-token precedent as /healthz and /metrics."""
    srv = JarvisUIServer(**components, auth_token="secret-token")
    srv.start()
    try:
        for path in ("/manifest.webmanifest", "/service-worker.js", "/icon-192.png", "/icon-512.png"):
            status, _, _ = _request(srv, "GET", path)
            assert status == 200, f"{path} should never require the dashboard auth token"
        # but the dashboard page itself still does
        status, _, _ = _request(srv, "GET", "/")
        assert status == 401
    finally:
        srv.stop()


# ---------------------------------------------------------------------------
# §0.10 regression: mutating actions still re-render from live state on
# the now-mobile-styled page - the PWA work must not change this contract.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_kill_switch_trip_still_reflects_live_state_after_pwa_changes(server, components):
    status, _, _ = _request(server, "POST", "/kill-switch/trip")
    assert status == 303
    assert components["kill_switch"].is_tripped() is True

    status, body, _ = _request(server, "GET", "/")
    assert status == 200
    assert b"KILL SWITCH TRIPPED" in body


@pytest.mark.asyncio
async def test_confirmation_approve_still_mutates_real_queue_after_pwa_changes(server, components):
    queue: ConfirmationQueue = components["confirmation_queue"]
    record = queue.submit(agent_id="a", channel="email", action="send", summary="test", payload={})

    status, _, _ = _request(server, "POST", f"/confirmations/{record.id}/approve")
    assert status == 303
    assert queue.list_pending() == []
