"""
PWA plumbing for the dashboard (Master Prompt Phase 26, §25).

A manifest + service worker + a pair of programmatically-drawn icons (via
Pillow, already a dependency for Phase 16's image editor - §0.8, don't add
a dependency speculatively) so the existing dashboard (§14, §13 Phase 11)
passes a PWA-installability check. Deliberately does not touch
`§12.3`'s `127.0.0.1`-default bind - a secure context for PWA
installability is satisfied by localhost itself, no TLS termination
needed for the common case; installing the dashboard on a phone still
requires the person's own LAN/VPN reachability, same posture as every
other self-hosted tool in this comparison class.

All three assets here are exempted from the dashboard's auth-token gate
in `server.py`, same precedent as `/healthz`/`/metrics` (§22.4/§22.9):
none of them carry any live security state (no confirmation-queue
contents, no audit log, no kill-switch state) - they are static PWA
plumbing, safe to serve to anyone who can already reach the bound host.

The service worker is deliberately network-first for every single
request, with a cache fallback only for genuine network failure - this
dashboard's whole reason for existing is live security state (§0.10);
silently serving a cached, stale confirmation-queue/kill-switch page
in place of a reachable live one would be exactly the kind of silent
staleness §0.2 forbids everywhere else in this codebase.
"""
from __future__ import annotations

import io
from functools import lru_cache
from typing import Any

from PIL import Image, ImageDraw

_BG = (17, 17, 17)  # matches dashboard._STYLE's body background #111
_FG = (192, 57, 43)  # matches dashboard._STYLE's action-red accent #c0392b


def _render_icon_png(size: int) -> bytes:
    """A simple, purely geometric mark (a ring plus a hand-drawn 'J'
    stroke) - no external font/asset dependency, no copyrighted logo,
    just shapes drawn with Pillow's primitives so this never needs a
    font file that may not exist in a minimal container image."""
    img = Image.new("RGB", (size, size), _BG)
    draw = ImageDraw.Draw(img)
    margin = size // 8
    ring_width = max(2, size // 20)
    draw.ellipse([margin, margin, size - margin, size - margin], outline=_FG, width=ring_width)

    # A simple 'J' stroke: a vertical bar with a curled foot, built from
    # a rectangle + a partial ellipse arc, both centered in the ring.
    bar_width = max(4, size // 12)
    bar_top = size // 3
    bar_bottom = int(size * 0.62)
    bar_x = size // 2 + size // 10
    draw.rectangle([bar_x, bar_top, bar_x + bar_width, bar_bottom], fill=_FG)
    hook_box = [size // 3, bar_bottom - bar_width, bar_x + bar_width, bar_bottom + size // 6]
    draw.arc(hook_box, start=90, end=200, fill=_FG, width=bar_width)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@lru_cache(maxsize=None)
def icon_png(size: int) -> bytes:
    """Cached - the icon never changes at runtime, so there's no reason
    to redraw it on every request (unlike `render_dashboard`, which must
    always reflect live state, §0.2's rule doesn't apply to a static
    asset like this one)."""
    return _render_icon_png(size)


def render_manifest() -> dict[str, Any]:
    return {
        "name": "JARVIS Control Center",
        "short_name": "JARVIS",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#282c34",
        "theme_color": "#282c34",
        "description": (
            "JARVIS AI OS control center - input-control indicator, "
            "confirmation queue, kill switch, audit log, and chat."
        ),
        "icons": [
            {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "maskable"},
        ],
    }


def render_service_worker() -> str:
    return """
const CACHE_NAME = 'jarvis-dashboard-shell-v1';

self.addEventListener('install', (event) => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener('fetch', (event) => {
  // Network-first, cache only as a last-resort fallback for a genuine
  // network failure - this page is live security state (confirmation
  // queue, kill switch, audit log), so a cached response only kicks in
  // when the real dashboard is truly unreachable, never as a shortcut.
  event.respondWith(
    fetch(event.request).then((response) => {
      const copy = response.clone();
      caches.open(CACHE_NAME).then((cache) => cache.put(event.request, copy));
      return response;
    }).catch(() => caches.match(event.request))
  );
});
""".strip()


def render_registration_script() -> str:
    """Injected into the dashboard page itself - registers the service
    worker only if the browser supports it (older/embedded WebViews may
    not), and never blocks page render either way."""
    return """
<script>
if ('serviceWorker' in navigator) {
  window.addEventListener('load', function() {
    navigator.serviceWorker.register('/service-worker.js').catch(function() {});
  });
}
</script>
""".strip()
