"""
Local control-center HTTP server (Master Prompt §14, §13 Phase 11).

Deliberately stdlib-only (`http.server`), matching the rest of this
codebase's "don't add a dependency speculatively" stance (§0.8) - a
single-user local dashboard does not need a web framework. This is the
one place the three §14 surfaces (input-control indicator, confirmation
queue, audit log) become something a human can actually act on, not just
look at: approving/rejecting a pending action or tripping/resetting the
kill switch here calls straight into the real `ConfirmationQueue` /
`KillSwitch` objects used by the rest of the system - there is no separate
UI-side copy of that state to drift out of sync.

Every mutating request re-renders the dashboard from live state before
responding (§0.2 in spirit: a UI action that "succeeds" without the
underlying state actually changing would be a silent failure).
"""
from __future__ import annotations

import logging
import re
import threading
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import json
from urllib.parse import parse_qs, urlsplit

import asyncio

from jarvis.boot.conversation import ConversationLoop
from jarvis.mcp.gateway.gateway import MCPGateway
from jarvis.memory.skills import SkillsRegistry
from jarvis.memory.store import MemoryStore
from jarvis.models.router.model_router import ModelRouter
from jarvis.observability.error_reporter import ErrorReporter
from jarvis.observability.health import HealthRegistry
from jarvis.observability.metrics import MetricsRegistry
from jarvis.security.confirmation_queue import (
    ConfirmationAlreadyResolvedError,
    ConfirmationNotFoundError,
    ConfirmationQueue,
)
from jarvis.security.dashboard_auth import _TOKEN_QUERY_PARAM, DashboardAuth
from jarvis.security.input_indicator import InputControlIndicator
from jarvis.security.kill_switch import KillSwitch
from jarvis.security.permission_broker import PermissionBroker
from jarvis.security.sessions import SessionManager, SessionNotFoundError
from jarvis.security.users import (
    InvalidCredentialsError,
    InvalidTOTPCodeError,
    TOTPRequiredError,
    User,
    UserNotFoundError,
    UserStore,
)
from jarvis.ui.dashboard import render_dashboard
from jarvis.ui.preferences import InvalidThemeError, UIPreferencesStore
from jarvis.ui.pwa import icon_png, render_manifest, render_service_worker

logger = logging.getLogger("jarvis.ui.server")

_CONFIRMATION_PATH = re.compile(r"^/confirmations/(?P<pending_id>[^/]+)/(?P<action>approve|reject)$")
_SESSION_COOKIE_NAME = "jarvis_session"


class JarvisUIServer:
    """Owns the HTTP server lifecycle; all request handling delegates to
    the live security-layer objects passed in here, never to a copy."""

    def __init__(
        self,
        *,
        confirmation_queue: ConfirmationQueue,
        input_indicator: InputControlIndicator,
        kill_switch: KillSwitch,
        permission_broker: PermissionBroker,
        mcp_gateway: MCPGateway | None = None,
        memory: MemoryStore | None = None,
        skills: SkillsRegistry | None = None,
        health: HealthRegistry | None = None,
        metrics: MetricsRegistry | None = None,
        error_reporter: ErrorReporter | None = None,
        model_router: ModelRouter | None = None,
        conversation: "ConversationLoop | None" = None,
        auth_token: str | None = None,
        user_store: "UserStore | None" = None,
        sessions: "SessionManager | None" = None,
        preferences: "UIPreferencesStore | None" = None,
        host: str = "127.0.0.1",
        port: int = 0,
    ):
        self.confirmation_queue = confirmation_queue
        self.input_indicator = input_indicator
        self.kill_switch = kill_switch
        self.permission_broker = permission_broker
        self.mcp_gateway = mcp_gateway
        self.memory = memory
        self.skills = skills
        self.health = health
        self.metrics = metrics
        self.error_reporter = error_reporter
        # Phase 30 (§4.1/§4.2): `model_router=None` (the default) preserves
        # the exact historical behavior every earlier phase's tests already
        # depend on - the new Model Router panel is opt-in on top of the
        # existing dashboard, same shape as `health`/`metrics` above.
        self.model_router = model_router
        # Phase 18 (§18.1): `conversation=None` (the default) preserves the
        # exact historical dashboard-only behavior every earlier phase's
        # tests already depend on — wiring in a real `ConversationLoop` is
        # what turns this from a read-only monitoring surface into the
        # primary interaction surface (chat panel below the fold, §18.1).
        self.conversation = conversation
        # Phase 13 (§22.9): `auth_token=None` (the default) preserves the
        # exact historical behavior every earlier phase's tests already
        # rely on — auth is opt-in, never a breaking change to an existing
        # caller of this constructor.
        self.auth = DashboardAuth(auth_token)
        # Phase 20 (§25): `user_store=None` (the default) preserves the
        # exact historical single-user behavior every earlier phase's
        # tests already depend on — multi-user/admin-gating is opt-in on
        # top of the existing token gate, never a breaking change to an
        # existing single-user caller of this constructor. `sessions`
        # only matters once `user_store` is set; a fresh `SessionManager`
        # is created automatically if one wasn't supplied, same "don't
        # force the caller to wire optional plumbing by hand" shape as
        # `DashboardAuth` already has.
        self.user_store = user_store
        self.sessions = sessions if sessions is not None else (SessionManager() if user_store else None)
        # Phase 29 (§25): `preferences=None` (the default) again preserves
        # exact historical behavior - the theme toggle simply renders
        # "system" and `/preferences/theme` 404s until a store is wired
        # in, same opt-in shape every prior optional dependency here uses.
        self.preferences = preferences

        handler = _make_handler(self)
        self._httpd = ThreadingHTTPServer((host, port), handler)
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self._httpd.server_address[1]

    @property
    def url(self) -> str:
        host = self._httpd.server_address[0]
        if isinstance(host, bytes):
            host = host.decode("utf-8")
        return f"http://{host}:{self.port}/"

    def render(self, *, current_user: "User | None" = None) -> str:
        return render_dashboard(
            confirmation_queue=self.confirmation_queue,
            input_indicator=self.input_indicator,
            kill_switch=self.kill_switch,
            permission_broker=self.permission_broker,
            mcp_gateway=self.mcp_gateway,
            memory=self.memory,
            skills=self.skills,
            health=self.health,
            metrics=self.metrics,
            error_reporter=self.error_reporter,
            model_router=self.model_router,
            auth_token=self.auth.token,
            chat_enabled=self.conversation is not None,
            multi_user_enabled=self.user_store is not None,
            current_username=current_user.username if current_user else None,
            current_user_is_admin=current_user.is_admin if current_user else False,
            theme=self.preferences.theme if self.preferences is not None else "system",
        )

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        logger.info("JARVIS control center listening at %s", self.url)

    def stop(self) -> None:
        # Phase 19 (§22.1): `HTTPServer.shutdown()` blocks until its
        # `serve_forever()` loop notices the shutdown request - if that
        # loop was never started, nothing will ever notice, and this
        # would hang forever. Graceful shutdown must be safe to call even
        # on a component that was constructed but never started (e.g. an
        # app that failed partway through `build()`), not just on the
        # happy path.
        if self._thread is not None:
            self._httpd.shutdown()
            self._thread.join(timeout=5)
            self._thread = None
        self._httpd.server_close()


def _make_handler(server: JarvisUIServer) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        # Quiet stdlib default logging to stderr; real logging goes through
        # the `logging` module like everything else in this codebase.
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            logger.debug("%s - %s", self.address_string(), format % args)

        def _send_html(self, status: int, html: str) -> None:
            body = html.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _redirect_home(self) -> None:
            self.send_response(303)
            self.send_header("Location", "/")
            self.end_headers()

        def _send_json(self, status: int, payload: dict[str, object]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _is_authorized(self, query: dict[str, list[str]]) -> bool:
            token = query.get(_TOKEN_QUERY_PARAM, [None])[0]
            return server.auth.is_authorized(
                header=self.headers.get("Authorization"), query_token=token
            )

        def _session_token_from_cookie(self) -> str | None:
            raw = self.headers.get("Cookie")
            if not raw:
                return None
            for part in raw.split(";"):
                name, _, value = part.strip().partition("=")
                if name == _SESSION_COOKIE_NAME and value:
                    return value
            return None

        def _current_user(self) -> "User | None":
            """Phase 20 (§25): the per-*person* identity layered on top of
            the existing shared dashboard token. Returns None whenever
            multi-user mode isn't configured, or the request has no
            valid/unexpired session — treated as "not logged in", not an
            error, so a read-only page view never breaks for it (only the
            admin-gated actions below actually require it)."""
            if server.user_store is None or server.sessions is None:
                return None
            token = self._session_token_from_cookie()
            if token is None:
                return None
            try:
                user_id = server.sessions.resolve(token)
                return server.user_store.get_user(user_id)
            except (SessionNotFoundError, UserNotFoundError):
                return None

        def _set_session_cookie(self, token: str) -> None:
            self.send_header(
                "Set-Cookie",
                f"{_SESSION_COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax",
            )

        def _clear_session_cookie(self) -> None:
            self.send_header(
                "Set-Cookie",
                f"{_SESSION_COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0",
            )

        def do_GET(self) -> None:  # noqa: N802
            parts = urlsplit(self.path)
            query = parse_qs(parts.query)

            # §22.4/§22.9: health and metrics are read-only, machine-facing
            # endpoints (a process supervisor's health-check probe) — never
            # gated behind the human dashboard's auth token, same as the
            # rest of this codebase never gates a read-only status check
            # behind a scope (§10.1 is about mutating/real-world actions).
            if parts.path == "/healthz":
                if server.health is None:
                    self._send_json(200, {"status": "unknown", "checks": []})
                else:
                    report = server.health.run()
                    status_code = 200 if report.overall.value != "unhealthy" else 503
                    self._send_json(status_code, report.as_dict())
                return

            if parts.path == "/metrics":
                if server.metrics is None:
                    self._send_json(200, {"counters": {}, "gauges": {}, "timers": {}})
                else:
                    self._send_json(200, server.metrics.snapshot())
                return

            # Phase 26 (§25): manifest/icons/service-worker carry zero live
            # security state (see pwa.py's module docstring) - same
            # never-gated-behind-a-scope precedent as /healthz and
            # /metrics just above, not a new exception to §10.1.
            if parts.path == "/manifest.webmanifest":
                self._send_json(200, render_manifest())
                return
            if parts.path == "/service-worker.js":
                self._send_bytes(200, "application/javascript; charset=utf-8", render_service_worker().encode("utf-8"))
                return
            if parts.path == "/icon-192.png":
                self._send_bytes(200, "image/png", icon_png(192))
                return
            if parts.path == "/icon-512.png":
                self._send_bytes(200, "image/png", icon_png(512))
                return

            if not self._is_authorized(query):
                self._send_html(401, "<h1>Unauthorized</h1><p>Missing or invalid ?token=.</p>")
                return

            if parts.path in ("/", ""):
                self._send_html(200, server.render(current_user=self._current_user()))
            else:
                self._send_html(404, "<h1>Not found</h1>")

        def do_POST(self) -> None:  # noqa: N802
            parts = urlsplit(self.path)
            query = parse_qs(parts.query)
            if not self._is_authorized(query):
                self._send_html(401, "<h1>Unauthorized</h1><p>Missing or invalid ?token=.</p>")
                return
            self.path = parts.path  # strip query for the existing exact-match routes below

            if self.path == "/chat":
                if server.conversation is None:
                    self._send_json(404, {"error": "conversation loop not configured"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(length) if length > 0 else b"{}"
                    payload = json.loads(raw or b"{}")
                    message = str(payload.get("message", ""))
                except (ValueError, json.JSONDecodeError):
                    self._send_json(400, {"error": "invalid JSON body"})
                    return
                result = asyncio.run(server.conversation.handle_turn(message))
                self._send_json(
                    200,
                    {
                        "reply": result.reply_text,
                        "handled_by": result.handled_by,
                        "degraded": result.degraded,
                    },
                )
                return

            if self.path == "/chat/stream":
                if server.conversation is None:
                    self._send_json(404, {"error": "conversation loop not configured"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(length) if length > 0 else b"{}"
                    payload = json.loads(raw or b"{}")
                    message = str(payload.get("message", ""))
                except (ValueError, json.JSONDecodeError):
                    self._send_json(400, {"error": "invalid JSON body"})
                    return
                token = query.get(_TOKEN_QUERY_PARAM, [None])[0]
                if server.auth.is_authorized(header=self.headers.get("Authorization"), query_token=token):
                    pass
                else:
                    self._send_json(401, {"error": "unauthorized"})
                    return
                try:
                    result = asyncio.run(server.conversation.handle_turn(message))
                    reply = result.reply_text or ""
                    body = json.dumps({
                        "reply": reply,
                        "handled_by": result.handled_by,
                        "degraded": result.degraded,
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except Exception as exc:
                    logger.error("chat_stream_failed: %s", str(exc))
                    body = json.dumps({"error": str(exc)}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                return

            if self.path == "/login":
                if server.user_store is None or server.sessions is None:
                    self._send_json(404, {"error": "multi-user mode not configured"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(length) if length > 0 else b"{}"
                    payload = json.loads(raw or b"{}")
                except (ValueError, json.JSONDecodeError):
                    self._send_json(400, {"error": "invalid JSON body"})
                    return
                username = str(payload.get("username", ""))
                password = str(payload.get("password", ""))
                totp_code = payload.get("totp_code")
                try:
                    user = server.user_store.authenticate(
                        username, password, totp_code=str(totp_code) if totp_code else None
                    )
                except TOTPRequiredError:
                    self._send_json(401, {"error": "totp_required"})
                    return
                except (InvalidCredentialsError, InvalidTOTPCodeError):
                    # Deliberately the same generic error for both a wrong
                    # password and a wrong 2FA code - never confirm to an
                    # unauthenticated caller which half of the check failed
                    # (§10-style: don't leak which secret was wrong).
                    self._send_json(401, {"error": "invalid_credentials"})
                    return
                token = server.sessions.create(user.user_id)
                self.send_response(200)
                self._set_session_cookie(token)
                body = json.dumps(
                    {"ok": True, "username": user.username, "is_admin": user.is_admin}
                ).encode("utf-8")
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/logout":
                token = self._session_token_from_cookie()
                if token is not None and server.sessions is not None:
                    server.sessions.revoke(token)
                self.send_response(303)
                self._clear_session_cookie()
                self.send_header("Location", "/")
                self.end_headers()
                return

            if self.path == "/kill-switch/trip":
                # Tripping the kill switch is a purely protective action
                # (it can only stop things, never start or approve one) -
                # deliberately not admin-gated, so any logged-in person (or
                # anyone at all, in single-user/no-multi-user mode) can
                # always hit the "stop everything" button (§0.7 spirit: an
                # emergency stop must never be harder to reach than the
                # thing it stops).
                server.kill_switch.trip(reason="dashboard")
                self._redirect_home()
                return
            if self.path == "/kill-switch/reset":
                if server.user_store is not None:
                    user = self._current_user()
                    if user is None or not user.is_admin:
                        self._send_json(403, {"error": "admin_required"})
                        return
                server.kill_switch.reset(reason="dashboard")
                self._redirect_home()
                return

            if self.path == "/preferences/theme":
                if server.preferences is None:
                    self._send_json(404, {"error": "preferences store not configured"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(length) if length > 0 else b""
                    theme = parse_qs(raw.decode("utf-8")).get("theme", [""])[0]
                except (ValueError, UnicodeDecodeError):
                    self._send_json(400, {"error": "invalid form body"})
                    return
                try:
                    server.preferences.set_theme(theme)
                except InvalidThemeError:
                    self._send_json(400, {"error": "invalid_theme"})
                    return
                self._redirect_home()
                return

            match = _CONFIRMATION_PATH.match(self.path)
            if match:
                pending_id = match.group("pending_id")
                action = match.group("action")
                if action == "approve" and server.user_store is not None:
                    # Approving lets a previously-drafted real-world action
                    # actually execute - admin-gated for the same reason
                    # kill-switch reset is, per §25's Phase 20 scope.
                    # Rejecting only ever blocks something, so it stays
                    # available to any logged-in person, same reasoning as
                    # kill-switch trip above.
                    user = self._current_user()
                    if user is None or not user.is_admin:
                        self._send_json(403, {"error": "admin_required"})
                        return
                try:
                    if action == "approve":
                        server.confirmation_queue.approve(pending_id)
                    else:
                        server.confirmation_queue.reject(pending_id, note="rejected via dashboard")
                except ConfirmationNotFoundError:
                    self._send_html(
                        404, f"<h1>No such pending action: {escape(pending_id)}</h1>"
                    )
                    return
                except ConfirmationAlreadyResolvedError as exc:
                    self._send_html(409, f"<h1>Already resolved</h1><p>{escape(str(exc))}</p>")
                    return
                self._redirect_home()
                return

            self._send_html(404, "<h1>Not found</h1>")

    return Handler
