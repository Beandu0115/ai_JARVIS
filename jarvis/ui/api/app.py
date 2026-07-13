"""
FastAPI adapter — thin REST + WebSocket layer over existing jarvis objects.

This is the new primary UI surface (Phase 31). It imports and calls the
same live backend objects the stdlib `server.py` already uses — never a
duplicate or cached copy of state. Every mutating action still goes through
PermissionBroker/audit log exactly as today.

The old stdlib dashboard (`jarvis/ui/server.py`) is preserved as a fallback
headless control surface; this adapter runs alongside it on a different port
or replaces it entirely depending on configuration.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, FileResponse

from jarvis.security.dashboard_auth import DashboardAuth, _TOKEN_QUERY_PARAM
from jarvis.security.kill_switch import KillSwitch
from jarvis.security.confirmation_queue import ConfirmationQueue
from jarvis.mcp.gateway.gateway import MCPGateway
from jarvis.observability.health import HealthRegistry
from jarvis.observability.metrics import MetricsRegistry
from jarvis.boot.conversation import ConversationLoop, TurnResult
from jarvis.memory.store import MemoryStore
from jarvis.memory.skills import SkillsRegistry
from jarvis.models.router.model_router import ModelRouter

logger = logging.getLogger("jarvis.ui.api")

app = FastAPI(title="JARVIS HUD API", version="0.30.0")


# -- Auth -------------------------------------------------------------------

class APIAdapterAuth:
    """Mirrors the stdlib server's auth exactly. Token can come from
    `?token=` query param or `Authorization: Bearer <token>` header."""

    def __init__(self, dashboard_auth: DashboardAuth):
        self._auth = dashboard_auth

    def is_authorized(
        self,
        *,
        query_token: str | None = None,
        bearer_token: str | None = None,
    ) -> bool:
        if not self._auth.enabled:
            return True
        presented = query_token or bearer_token
        if presented is None:
            return False
        return self._auth.is_authorized(header=f"Bearer {presented}", query_token=None)


def _extract_auth(request: Any) -> tuple[str | None, str | None]:
    """Extract (query_token, bearer_token) from a FastAPI Request."""
    query_token = request.query_params.get(_TOKEN_QUERY_PARAM)
    auth_header = request.headers.get("Authorization", "")
    bearer_token = None
    if auth_header.startswith("Bearer "):
        bearer_token = auth_header[len("Bearer ") :]
    return query_token, bearer_token


async def _require_auth(request: Any, auth_adapter: APIAdapterAuth) -> None:
    query_token, bearer_token = _extract_auth(request)
    if not auth_adapter.is_authorized(query_token=query_token, bearer_token=bearer_token):
        raise HTTPException(status_code=401, detail="unauthorized")


# -- Event system (WebSocket multiplexer) -----------------------------------

class EventType(str, Enum):
    AGENT_STATUS = "agent.status"
    CHAT_TOKEN = "chat.token"
    CHAT_TURN_COMPLETE = "chat.turn_complete"
    TOOL_CALL = "tool.call"
    KILLSWITCH_TRIPPED = "killswitch.tripped"
    KILLSWITCH_RESET = "killswitch.reset"
    CONFIRMATION_PENDING = "confirmation.pending"
    CONFIRMATION_RESOLVED = "confirmation.resolved"
    INPUT_CONTROL_CHANGED = "input_control.changed"
    HEALTH_CHANGED = "health.changed"


@dataclass
class WSClient:
    id: str
    websocket: WebSocket
    subscriptions: set[EventType] = field(default_factory=set)
    connected_at: float = field(default_factory=time.time)


class EventBroadcaster:
    """Single multiplexed WebSocket channel. Clients subscribe to event
    types they care about; the backend pushes events only to interested
    subscribers."""

    def __init__(self) -> None:
        self._clients: dict[str, WSClient] = {}
        self._lock = asyncio.Lock()

    async def register(self, websocket: WebSocket, subscriptions: list[EventType]) -> str:
        client_id = uuid.uuid4().hex[:12]
        await websocket.accept()
        async with self._lock:
            self._clients[client_id] = WSClient(
                id=client_id,
                websocket=websocket,
                subscriptions=set(subscriptions),
            )
        logger.info("ws_client_connected id=%s subs=%s", client_id, [e.value for e in subscriptions])
        return client_id

    async def unregister(self, client_id: str) -> None:
        async with self._lock:
            client = self._clients.pop(client_id, None)
        if client:
            try:
                await client.websocket.close()
            except Exception:
                pass
        logger.info("ws_client_disconnected id=%s", client_id)

    async def broadcast(self, event_type: EventType, data: dict[str, Any]) -> None:
        """Send `data` to all clients subscribed to `event_type`."""
        async with self._lock:
            dead: list[str] = []
            for client_id, client in self._clients.items():
                if event_type not in client.subscriptions:
                    continue
                try:
                    payload = json.dumps({"type": event_type.value, "data": data})
                    await client.websocket.send_text(payload)
                except Exception:
                    dead.append(client_id)
            for cid in dead:
                self._clients.pop(cid, None)


broadcaster = EventBroadcaster()


# -- Backend object container (set at startup, never None after init) --------

class BackendObjects:
    """Holds references to the live backend components. The adapter never
    creates these — they're injected by `JarvisApp` at startup, exactly
    like the stdlib `JarvisUIServer` constructor."""

    def __init__(
        self,
        *,
        kill_switch: KillSwitch,
        confirmation_queue: ConfirmationQueue,
        mcp_gateway: MCPGateway | None = None,
        health: HealthRegistry | None = None,
        metrics: MetricsRegistry | None = None,
        conversation: ConversationLoop | None = None,
        memory: MemoryStore | None = None,
        skills: SkillsRegistry | None = None,
        model_router: ModelRouter | None = None,
        input_indicator: Any | None = None,
        permission_broker: Any | None = None,
        preferences: Any | None = None,
    ):
        self.kill_switch = kill_switch
        self.confirmation_queue = confirmation_queue
        self.mcp_gateway = mcp_gateway
        self.health = health
        self.metrics = metrics
        self.conversation = conversation
        self.memory = memory
        self.skills = skills
        self.model_router = model_router
        self.input_indicator = input_indicator
        self.permission_broker = permission_broker
        self.preferences = preferences


_backend: BackendObjects | None = None
_dashboard_auth: DashboardAuth | None = None


def init_backend(
    *,
    auth_token: str | None = None,
    **kwargs: Any,
) -> None:
    global _backend, _dashboard_auth
    _backend = BackendObjects(**kwargs)
    _dashboard_auth = DashboardAuth(auth_token)


def get_backend() -> BackendObjects:
    if _backend is None:
        raise HTTPException(status_code=503, detail="adapter not initialized")
    return _backend


def get_auth_adapter() -> APIAdapterAuth:
    if _dashboard_auth is None:
        raise HTTPException(status_code=503, detail="auth not initialized")
    return APIAdapterAuth(_dashboard_auth)


# -- REST endpoints ---------------------------------------------------------

@app.get("/api/healthz")
async def healthz() -> JSONResponse:
    be = get_backend()
    if be.health is None:
        return JSONResponse({"status": "unknown", "checks": []})
    report = be.health.run()
    status_code = 200 if report.overall.value != "unhealthy" else 503
    return JSONResponse(report.as_dict(), status_code=status_code)


@app.get("/api/metrics")
async def metrics() -> JSONResponse:
    be = get_backend()
    if be.metrics is None:
        return JSONResponse({"counters": {}, "gauges": {}, "timers": {}})
    return JSONResponse(be.metrics.snapshot())


@app.post("/api/chat")
async def chat(
    request: Request,
) -> JSONResponse:
    be = get_backend()
    auth = get_auth_adapter()
    await _require_auth(request, auth)

    if be.conversation is None:
        return JSONResponse({"error": "conversation loop not configured"}, status_code=404)

    try:
        body = await request.json()
    except Exception:
        body = {}

    message = str(body.get("message", "")).strip()
    if not message:
        return JSONResponse({"error": "message required"}, status_code=400)

    try:
        result: TurnResult = await asyncio.get_event_loop().run_in_executor(
            None, lambda: asyncio.run(be.conversation.handle_turn(message))
        )
        return JSONResponse({
            "reply": result.reply_text,
            "handled_by": result.handled_by,
            "degraded": result.degraded,
        })
    except Exception as exc:
        logger.error("chat_failed: %s", str(exc))
        return JSONResponse({"error": str(exc)}, status_code=500)


@app.post("/api/kill-switch/trip")
async def kill_switch_trip(
    request: Request,
) -> JSONResponse:
    be = get_backend()
    auth = get_auth_adapter()
    await _require_auth(request, auth)

    be.kill_switch.trip(reason="hud")
    await broadcaster.broadcast(EventType.KILLSWITCH_TRIPPED, {"tripped": True, "reason": "hud"})
    return JSONResponse({"tripped": True})


@app.post("/api/kill-switch/reset")
async def kill_switch_reset(
    request: Request,
) -> JSONResponse:
    be = get_backend()
    auth = get_auth_adapter()
    await _require_auth(request, auth)

    be.kill_switch.reset(reason="hud")
    await broadcaster.broadcast(EventType.KILLSWITCH_RESET, {"tripped": False, "reason": "hud"})
    return JSONResponse({"tripped": False})


@app.get("/api/kill-switch/status")
async def kill_switch_status() -> JSONResponse:
    be = get_backend()
    return JSONResponse({"tripped": be.kill_switch.is_tripped(), "history": [
        {"tripped": e.tripped, "timestamp": e.timestamp, "reason": e.reason}
        for e in be.kill_switch.history()
    ]})


@app.post("/api/confirmations/{pending_id}/approve")
async def approve_confirmation(
    request: Request,
    pending_id: str,
) -> JSONResponse:
    be = get_backend()
    auth = get_auth_adapter()
    await _require_auth(request, auth)

    try:
        record = be.confirmation_queue.approve(pending_id)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    await broadcaster.broadcast(EventType.CONFIRMATION_RESOLVED, {
        "id": record.id,
        "status": record.status,
        "channel": record.channel,
        "summary": record.summary,
    })
    return JSONResponse({"approved": True, "id": pending_id})


@app.post("/api/confirmations/{pending_id}/reject")
async def reject_confirmation(
    request: Request,
    pending_id: str,
) -> JSONResponse:
    be = get_backend()
    auth = get_auth_adapter()
    await _require_auth(request, auth)

    try:
        record = be.confirmation_queue.reject(pending_id, note="rejected via hud")
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    await broadcaster.broadcast(EventType.CONFIRMATION_RESOLVED, {
        "id": record.id,
        "status": record.status,
        "channel": record.channel,
        "summary": record.summary,
    })
    return JSONResponse({"rejected": True, "id": pending_id})


@app.get("/api/confirmations")
async def list_confirmations() -> JSONResponse:
    be = get_backend()
    pending = be.confirmation_queue.list_pending()
    return JSONResponse({"pending": [
        {
            "id": p.id,
            "agent_id": p.agent_id,
            "channel": p.channel,
            "action": p.action,
            "summary": p.summary,
            "created_at": p.created_at,
            "status": p.status,
        }
        for p in pending
    ]})


@app.get("/api/audit-log")
async def audit_log() -> JSONResponse:
    be = get_backend()
    rows: list[dict[str, Any]] = []

    if be.permission_broker is not None:
        for record in be.permission_broker.audit_log():
            rows.append({
                "timestamp": record.timestamp,
                "type": "permission_check",
                "agent_id": record.agent_id,
                "scope": str(record.scope),
                "allowed": record.allowed,
            })

    if be.mcp_gateway is not None:
        for call in be.mcp_gateway.call_log():
            rows.append({
                "timestamp": call.timestamp,
                "type": "mcp_tool_call",
                "agent_id": call.agent_id,
                "detail": f"{call.domain}.{call.action}:{call.resource}",
                "allowed": call.allowed and not call.error,
                "error": call.error,
            })

    rows.sort(key=lambda r: r.get("timestamp", 0), reverse=True)
    return JSONResponse({"entries": rows[:200]})


@app.get("/api/models")
async def list_models() -> JSONResponse:
    be = get_backend()
    if be.model_router is None:
        return JSONResponse({"models": []})
    statuses = be.model_router.list_models()
    return JSONResponse({"models": [
        {
            "name": s.name,
            "tier": s.tier,
            "healthy": s.healthy,
            "is_default": s.is_default,
        }
        for s in statuses
    ]})


@app.get("/api/memory")
async def list_memory() -> JSONResponse:
    be = get_backend()
    result: dict[str, Any] = {}
    if be.memory is not None:
        result["facts"] = len(be.memory)
    if be.skills is not None:
        result["skills_active"] = be.skills.active_count()
        result["skills_total_versions"] = len(be.skills)
    return JSONResponse(result)


@app.get("/api/memory/records")
async def list_memory_records(
    kind: str | None = None,
    top_k: int = 50,
) -> JSONResponse:
    be = get_backend()
    if be.memory is None:
        return JSONResponse({"records": []})
    try:
        recalled = be.memory.recall("", kind=kind, top_k=top_k)
        return JSONResponse({"records": [
            {
                "id": r.id,
                "text": r.text,
                "kind": r.kind,
                "source": r.source,
                "created_at": r.created_at,
                "score": score,
            }
            for r, score in recalled
        ]})
    except Exception as exc:
        logger.error("memory_records_failed: %s", str(exc))
        return JSONResponse({"records": [], "error": str(exc)}, status_code=500)


@app.get("/api/skills")
async def list_skills() -> JSONResponse:
    be = get_backend()
    if be.skills is None:
        return JSONResponse({"skills": []})
    result: list[dict[str, Any]] = []
    for head_id in be.skills._heads.values():
        version = be.skills._versions[head_id]
        result.append({
            "id": version.id,
            "family_id": version.family_id,
            "name": version.name,
            "description": version.description,
            "version": version.version,
            "status": version.status,
            "steps": version.steps,
            "success_count": version.success_count,
            "failure_count": version.failure_count,
            "created_at": version.created_at,
        })
    result.sort(key=lambda s: s["created_at"], reverse=True)
    return JSONResponse({"skills": result})


@app.get("/api/rag/query")
async def rag_query(q: str, top_k: int = 5) -> JSONResponse:
    be = get_backend()
    if be.memory is None:
        return JSONResponse({"query": q, "results": []})
    try:
        recalled = be.memory.recall(q, top_k=top_k)
        return JSONResponse({
            "query": q,
            "results": [
                {
                    "id": r.id,
                    "text": r.text,
                    "kind": r.kind,
                    "source": r.source,
                    "score": score,
                }
                for r, score in recalled
            ],
        })
    except Exception as exc:
        logger.error("rag_query_failed: %s", str(exc))
        return JSONResponse({"query": q, "results": [], "error": str(exc)}, status_code=500)


@app.get("/api/agents")
async def list_agents() -> JSONResponse:
    be = get_backend()
    known_agents = [
        {"id": "agent.planner", "name": "Planner", "role": "task decomposition"},
        {"id": "agent.coding", "name": "Coding", "role": "code execution"},
        {"id": "agent.research", "name": "Research", "role": "deep research"},
        {"id": "agent.analysis", "name": "Analysis", "role": "data analysis"},
        {"id": "agent.communication", "name": "Communication", "role": "email/messaging"},
        {"id": "agent.vision_automation", "name": "Vision/Automation", "role": "desktop automation"},
        {"id": "agent.fast_response", "name": "Fast Response", "role": "trivial queries"},
    ]

    metrics_snapshot = be.metrics.snapshot() if be.metrics else {}
    counters = metrics_snapshot.get("counters", {})
    timers = metrics_snapshot.get("timers", {})

    agents = []
    for agent in known_agents:
        turn_count = counters.get("conversation.turns.total", 0)
        agent_timer = timers.get("conversation.model_router.latency")
        agents.append({
            "id": agent["id"],
            "name": agent["name"],
            "role": agent["role"],
            "state": "idle",
            "turns": turn_count,
            "latency_avg_s": agent_timer.avg_s if agent_timer else None,
            "latency_p95_s": agent_timer.p95_s if agent_timer else None,
        })
    return JSONResponse({"agents": agents})


@app.get("/api/integrations")
async def list_integrations() -> JSONResponse:
    be = get_backend()
    if be.mcp_gateway is None:
        return JSONResponse({"integrations": []})

    integrations = []
    for domain, server in be.mcp_gateway._servers.items():
        integrations.append({
            "domain": domain,
            "scopes": [],
        })
    return JSONResponse({"integrations": integrations})


@app.get("/api/automation/sessions")
async def list_automation_sessions() -> JSONResponse:
    be = get_backend()
    sessions = []
    if be.input_indicator is not None:
        sessions.append({
            "id": "default",
            "name": "Default Session",
            "active": be.input_indicator.is_held(),
            "holder": getattr(be.input_indicator, "_holder", None),
        })
    return JSONResponse({"sessions": sessions})


@app.get("/api/settings/theme")
async def get_theme() -> JSONResponse:
    be = get_backend()
    if be.preferences is None:
        return JSONResponse({"theme": "system"})
    return JSONResponse({"theme": be.preferences.theme})


@app.post("/api/settings/theme")
async def set_theme(request: Request) -> JSONResponse:
    be = get_backend()
    auth = get_auth_adapter()
    await _require_auth(request, auth)
    if be.preferences is None:
        return JSONResponse({"error": "preferences store not configured"}, status_code=404)
    try:
        body = await request.json()
    except Exception:
        body = {}
    theme = str(body.get("theme", "")).strip()
    if not theme:
        return JSONResponse({"error": "theme required"}, status_code=400)
    try:
        be.preferences.set_theme(theme)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"theme": be.preferences.theme})


@app.get("/api/settings/providers")
async def list_providers() -> JSONResponse:
    be = get_backend()
    providers = []
    if be.model_router is not None:
        for status in be.model_router.list_models():
            providers.append({
                "name": status.name,
                "tier": status.tier,
                "healthy": status.healthy,
                "is_default": status.is_default,
                "configured": True,
            })
    return JSONResponse({"providers": providers})


@app.get("/api/settings/presets")
async def list_presets() -> JSONResponse:
    be = get_backend()
    if be.preferences is None:
        return JSONResponse({"presets": []})
    return JSONResponse({"presets": [p.to_dict() for p in be.preferences.list_presets()]})


# -- WebSocket --------------------------------------------------------------

@app.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket,
    token: str | None = Query(None),
) -> None:
    be = get_backend()
    auth = get_auth_adapter()

    if not auth.is_authorized(query_token=token):
        await websocket.close(code=4001)
        return

    subscriptions_str = websocket.query_params.get("subscribe", "")
    requested: list[EventType] = []
    for raw in subscriptions_str.split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            requested.append(EventType(raw))
        except ValueError:
            pass

    client_id = await broadcaster.register(websocket, requested)

    # Push current state immediately upon connection
    try:
        state: dict[str, Any] = {}
        state["killswitch"] = {"tripped": be.kill_switch.is_tripped()}
        pending = be.confirmation_queue.list_pending()
        state["confirmations"] = {
            "pending": [
                {"id": p.id, "channel": p.channel, "summary": p.summary, "created_at": p.created_at}
                for p in pending
            ]
        }
        if be.health is not None:
            report = be.health.run()
            state["health"] = {"overall": report.overall.value, "checks": [
                {"name": c.name, "state": c.state.value, "detail": c.detail}
                for c in report.checks
            ]}

        await websocket.send_text(json.dumps({
            "type": "state.snapshot",
            "data": state,
        }))
    except Exception:
        pass

    async def _stream_chat(message_text: str) -> None:
        if be.conversation is None:
            await websocket.send_text(json.dumps({
                "type": "chat.turn_complete",
                "data": {"reply": "conversation loop not configured", "handled_by": "error", "degraded": True},
            }))
            return

        await broadcaster.broadcast(EventType.AGENT_STATUS, {
            "agent_id": "conversation",
            "state": "running",
            "task": "processing turn",
        })

        try:
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(None, lambda: asyncio.run(be.conversation.handle_turn(message_text)))
            reply = result.reply_text or "(no reply)"
            chunk_size = 4
            for i in range(0, len(reply), chunk_size):
                chunk = reply[i:i + chunk_size]
                await websocket.send_text(json.dumps({
                    "type": "chat.token",
                    "data": {"token": chunk, "index": i},
                }))
                await asyncio.sleep(0)

            await websocket.send_text(json.dumps({
                "type": "chat.turn_complete",
                "data": {
                    "reply": reply,
                    "handled_by": result.handled_by,
                    "degraded": result.degraded,
                },
            }))

            if be.mcp_gateway is not None:
                recent_calls = be.mcp_gateway.call_log()[-5:]
                for call in recent_calls:
                    await websocket.send_text(json.dumps({
                        "type": "tool.call",
                        "data": {
                            "domain": call.domain,
                            "action": call.action,
                            "resource": call.resource,
                            "agent_id": call.agent_id,
                            "allowed": call.allowed and not call.error,
                            "error": call.error,
                        },
                    }))
        except Exception as exc:
            logger.error("ws_chat_stream_failed: %s", str(exc))
            await websocket.send_text(json.dumps({
                "type": "chat.turn_complete",
                "data": {"reply": f"Error: {exc}", "handled_by": "error", "degraded": True},
            }))
        finally:
            await broadcaster.broadcast(EventType.AGENT_STATUS, {
                "agent_id": "conversation",
                "state": "idle",
                "task": None,
            })

    try:
        while True:
            msg = await websocket.receive_text()
            try:
                data = json.loads(msg)
                msg_type = data.get("type")
                if msg_type == "ping":
                    await websocket.send_text(json.dumps({"type": "pong"}))
                elif msg_type == "chat.start":
                    message_text = str(data.get("message", "")).strip()
                    if message_text:
                        asyncio.get_event_loop().create_task(_stream_chat(message_text))
            except Exception:
                pass
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        await broadcaster.unregister(client_id)


# -- Static file serving (for built HUD bundle) -----------------------------

_hud_dist = Path(__file__).parent.parent.parent / "ui" / "hud" / "dist"


@app.get("/")
async def serve_hud() -> FileResponse:
    if _hud_dist.exists() and (_hud_dist / "index.html").exists():
        return FileResponse(_hud_dist / "index.html")
    return JSONResponse({
        "message": "JARVIS HUD API running",
        "docs": "/docs",
        "healthz": "/api/healthz",
        "websocket": "/ws",
    })


if _hud_dist.exists():
    from fastapi.staticfiles import StaticFiles
    app.mount("/static", StaticFiles(directory=str(_hud_dist)), name="hud-static")
