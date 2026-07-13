"""
`JarvisApp` — the real, runnable entrypoint (Master Prompt §22.1, Phase 13).

Production-readiness gap this closes, the biggest one identified in §22's
gap analysis: every phase through 12 built and tested a component in
isolation, but nothing ever assembled config -> logging -> security layer
-> MCP gateway/servers -> model router -> memory/skills -> observability
-> UI -> conversation loop into one process a person can actually start.
This module is that assembly. `python -m jarvis run` (see `__main__.py`)
is the thin CLI wrapper around `JarvisApp.build()` / `.start()` / `.run_forever()`.

Startup order matters and is enforced top-to-bottom in `build()`:
  1. logging (so every later step's log lines are actually captured)
  2. config validation (§22.6) — fail fast, before anything touches disk
     or the network, with the *complete* list of problems (§0.2)
  3. security layer (kill switch, confirmation queue, permission broker)
     — must exist before the MCP gateway, which depends on it
  4. MCP gateway + whatever servers have real credentials configured
  5. model router (cloud provider only registered if a key is present;
     local fallback is always registered — the router must never have
     zero providers, §4.2)
  6. memory/skills — loaded from disk if a prior snapshot exists
  7. observability (metrics, health checks wired to the real components
     above, error reporter) and cost tracker
  8. UI server + backup scheduler, both started only in `start()`, not
     `build()` — construction and "went live" are deliberately separate
     steps so tests can build an app without binding a socket or
     spawning a background task.

Graceful shutdown (`stop()`) snapshots memory/skills, stops the backup
scheduler and UI server, in reverse order — losing zero in-memory state
on a clean SIGTERM is the whole point of persisting anything at all.
"""
from __future__ import annotations

import asyncio
import logging
import signal
from pathlib import Path
from typing import Any

from jarvis.agents.fast_response import FastResponseAgent
from jarvis.boot.conversation import ConversationLoop
from jarvis.config.secrets import SecretsStore
from jarvis.config.settings import Config
from jarvis.config.validation import validate_config
from jarvis.mcp.gateway.gateway import MCPGateway
from jarvis.mcp.servers.admin_tokens_webhooks_server import APITokensMCPServer, WebhooksMCPServer
from jarvis.mcp.servers.calendar_server import CalendarMCPServer, GoogleCalendarProvider
from jarvis.mcp.servers.caldav_calendar_server import CalDAVCalendarBackend, CalDAVCalendarMCPServer
from jarvis.mcp.servers.documents_server import DocumentsMCPServer
from jarvis.mcp.servers.filesystem_server import FilesystemMCPServer
from jarvis.mcp.servers.notes_tasks_server import NotesTasksMCPServer
from jarvis.mcp.servers.search_server import BraveSearchProvider, LocalSearchProvider, SearchMCPServer
from jarvis.memory.backup import BackupScheduler
from jarvis.memory.skills import SkillsRegistry
from jarvis.memory.store import MemoryStore
from jarvis.models.providers.cloud_provider import CloudModelProvider
from jarvis.models.providers.local_provider import LocalModelProvider
from jarvis.models.router.model_router import ModelRouter
from jarvis.models.slm.local_provider import LocalSLMProvider, TemplateSLMBackend
from jarvis.models.slm.router import SLMRouter
from jarvis.notifications.webhooks import WebhookDispatcher, WebhookRegistry
from jarvis.observability.error_reporter import ErrorReporter
from jarvis.observability.health import HealthRegistry, HealthResult, HealthState
from jarvis.observability.logging_config import configure_logging_from_config
from jarvis.observability.metrics import MetricsRegistry
from jarvis.resilience.cost_tracker import CostTracker
from jarvis.security.api_tokens import APITokenStore
from jarvis.security.confirmation_queue import ConfirmationQueue
from jarvis.security.dashboard_auth import generate_token
from jarvis.security.input_indicator import InputControlIndicator
from jarvis.security.kill_switch import KillSwitch
from jarvis.security.permission_broker import PermissionBroker, Scope
from jarvis.security.sessions import SessionManager
from jarvis.security.users import UserStore
from jarvis.ui.preferences import ChatSessionManager, UIPreferencesStore
from jarvis.ui.server import JarvisUIServer
from jarvis.ui.api.app import app as hud_api_app, init_backend as hud_init_backend, broadcaster, EventType

logger = logging.getLogger("jarvis.boot.app")


class JarvisApp:
    """Owns every top-level component's lifecycle. `build()` constructs
    everything; `start()`/`stop()` govern what actually runs (sockets,
    background tasks) — see module docstring for why those are split."""

    def __init__(self, *, config: Config, secrets: SecretsStore, data_dir: Path) -> None:
        self.config = config
        self.secrets = secrets
        self.data_dir = data_dir

        self.kill_switch = KillSwitch()
        self.confirmation_queue = ConfirmationQueue(render_path=data_dir / "pending.html")
        self.input_indicator = InputControlIndicator(render_path=data_dir / "indicator.html")
        self.permission_broker = PermissionBroker()
        self.mcp_gateway = MCPGateway(self.permission_broker)

        self.metrics = MetricsRegistry()
        self.error_reporter = ErrorReporter()
        self.cost_tracker = CostTracker()
        self.health = HealthRegistry()

        self.model_router = ModelRouter()
        self.slm_router = SLMRouter()
        self.memory: MemoryStore | None = None
        self.skills: SkillsRegistry | None = None
        self.fast_response: FastResponseAgent | None = None
        self.conversation: ConversationLoop | None = None
        self.ui_server: JarvisUIServer | None = None
        self.api_adapter: Any | None = None
        self.api_adapter_task: asyncio.Task | None = None
        self.api_adapter_app: Any | None = None
        self.auth_token: str | None = None
        self.user_store: UserStore | None = None
        self.sessions: SessionManager | None = None
        self._backup_schedulers: list[BackupScheduler] = []
        self._shutdown_event: asyncio.Event | None = None
        self.api_token_store: APITokenStore | None = None
        self.webhook_registry: WebhookRegistry | None = None
        self.webhook_dispatcher: WebhookDispatcher | None = None
        self.preferences: UIPreferencesStore | None = None
        self.chat_sessions: ChatSessionManager | None = None

    # -- construction --------------------------------------------------------

    @classmethod
    async def build(
        cls,
        *,
        config: Config | None = None,
        secrets: SecretsStore | None = None,
        data_dir: str | Path | None = None,
    ) -> "JarvisApp":
        config = config or Config.load()
        configure_logging_from_config(config)

        data_dir = Path(data_dir) if data_dir is not None else Path.home() / ".jarvis"
        data_dir.mkdir(parents=True, exist_ok=True)
        secrets = secrets or SecretsStore()

        validate_config(config, secrets)  # raises ConfigValidationError with every problem, §22.6

        app = cls(config=config, secrets=secrets, data_dir=data_dir)
        app._wire_mcp_servers()
        app._wire_model_router()
        app._wire_memory_and_skills()
        app._wire_phase14_servers()
        app._wire_phase28_servers()
        app._wire_fast_response()
        app._wire_health_checks()
        app._wire_conversation_loop()
        app._wire_ui_server()
        app._wire_api_adapter()
        logger.info("JarvisApp built data_dir=%s", data_dir)
        return app

    def _wire_mcp_servers(self) -> None:
        fs_root = str(self.data_dir)
        self.mcp_gateway.register_server(FilesystemMCPServer(allowed_roots=[fs_root]))
        self.permission_broker.grant("agent.system", Scope("filesystem", "read", fs_root))
        self.permission_broker.grant("agent.system", Scope("filesystem", "write", fs_root))

        # Phase 21 (§25): always register - cloud-preferred (Brave, when a
        # key is configured) with a local-fallback tier (self-hosted
        # SearXNG) that needs no API key at all. This replaces the old
        # register-only-if-key-present gate; "no cloud dependency for
        # search" is the whole point of this phase.
        search_key = self.secrets.get("search_api_key")
        local_search_url = self.config.get("search.local_url")
        self.mcp_gateway.register_server(
            SearchMCPServer(
                provider=BraveSearchProvider(api_key=search_key) if search_key else None,
                local_provider=LocalSearchProvider(base_url=local_search_url),
            )
        )
        if not search_key:
            logger.info(
                "no search_api_key configured — search MCP server registered local-only (Phase 21)"
            )

    def _wire_phase14_servers(self) -> None:
        """Phase 14 (§21): Documents + Notes/Tasks MCP servers always
        register (they need no external credentials — Documents is
        path-scoped local file access, Notes/Tasks reuses the in-process
        `MemoryStore` already wired above). Calendar mirrors the
        search/email pattern — only registered when a real OAuth token is
        configured, never a fake/no-op stand-in (§0.3)."""
        docs_root = str(self.data_dir / "documents")
        self.mcp_gateway.register_server(DocumentsMCPServer(allowed_roots=[docs_root]))
        self.permission_broker.grant("agent.system", Scope("documents", "read", docs_root))
        self.permission_broker.grant("agent.system", Scope("documents", "write", docs_root))
        self.permission_broker.grant("agent.system", Scope("documents", "append", docs_root))

        assert self.memory is not None
        self.mcp_gateway.register_server(NotesTasksMCPServer(store=self.memory))
        self.permission_broker.grant("agent.system", Scope("notes_tasks", "create_note", "*"))
        self.permission_broker.grant("agent.system", Scope("notes_tasks", "create_task", "*"))
        self.permission_broker.grant("agent.system", Scope("notes_tasks", "complete_task", "*"))
        self.permission_broker.grant("agent.system", Scope("notes_tasks", "list", "*"))

        calendar_token = self.secrets.get("calendar_oauth_token")
        if calendar_token:
            self.mcp_gateway.register_server(
                CalendarMCPServer(provider=GoogleCalendarProvider(oauth_token=calendar_token))
            )
            self.permission_broker.grant("agent.system", Scope("calendar", "create_event", "*"))
            self.permission_broker.grant("agent.system", Scope("calendar", "list_events", "*"))
        else:
            logger.info("no calendar_oauth_token configured — calendar MCP server not registered")

        # Phase 25 (§25): CalDAV backend, alongside (not instead of) the
        # Google Calendar server above - own domain (`caldav_calendar`,
        # `MCPGateway` keys one server per domain), same conditional-
        # registration pattern: only registers when real CalDAV
        # credentials are configured, never a fake/no-op stand-in (§0.3).
        caldav_url = self.config.get("calendar.caldav_url")
        caldav_username = self.secrets.get("caldav_username")
        caldav_password = self.secrets.get("caldav_password")
        if caldav_url and caldav_username and caldav_password:
            self.mcp_gateway.register_server(
                CalDAVCalendarMCPServer(
                    backend=CalDAVCalendarBackend(
                        base_url=caldav_url, username=caldav_username, password=caldav_password
                    )
                )
            )
            self.permission_broker.grant("agent.system", Scope("caldav_calendar", "create_event", "*"))
            self.permission_broker.grant("agent.system", Scope("caldav_calendar", "list_events", "*"))
            self.permission_broker.grant("agent.system", Scope("caldav_calendar", "delete_event", "*"))
            self.permission_broker.grant("agent.system", Scope("caldav_calendar", "export_ics", "*"))
            self.permission_broker.grant("agent.system", Scope("caldav_calendar", "import_ics", "*"))
        else:
            logger.info("no CalDAV credentials configured — CalDAV calendar MCP server not registered")

    def _wire_phase28_servers(self) -> None:
        """Phase 28 (§25): API tokens + webhooks always register — like
        Documents/Notes-Tasks (§21), neither needs an external credential
        to exist, only a place on disk to persist to. Both domains are
        already in `permission_broker.ADMIN_ONLY_DOMAINS`, so the actual
        "can this person do this" gate is Phase 20's admin-privilege
        check at the caller (dashboard/CLI) — the same shape kill-switch
        reset and confirmation-approve already use (`ui/server.py`) —
        never a second authorization scheme bolted on here. `agent.system`
        gets the same broad internal-system grant every other
        always-on server above already gets; it is the *human* privilege
        check upstream of `gateway.call` that actually restricts who can
        reach these actions in practice."""
        self.api_token_store = APITokenStore(path=self.data_dir / "api_tokens.json")
        self.webhook_registry = WebhookRegistry(path=self.data_dir / "webhooks.json")

        self.mcp_gateway.register_server(APITokensMCPServer(self.api_token_store))
        self.mcp_gateway.register_server(WebhooksMCPServer(self.webhook_registry))
        for action in ("create", "list", "revoke"):
            self.permission_broker.grant("agent.system", Scope("api_tokens", action, "*"))
            self.permission_broker.grant("agent.system", Scope("webhooks", action, "*"))

        # Delivers a signed payload to every live webhook scoped to a
        # domain whenever a call in that domain succeeds — registered as
        # a gateway post-call hook (§28), not a second place tool calls
        # are observed from.
        self.webhook_dispatcher = WebhookDispatcher(self.webhook_registry, self.mcp_gateway)
        self.mcp_gateway.register_post_call_hook(self.webhook_dispatcher.on_call)

    def _wire_model_router(self) -> None:
        # Local fallback is unconditional — §4.2 requires the router to
        # always have *something* to fall back to.
        self.model_router.register(LocalModelProvider(), is_default=True)
        self.slm_router.register(LocalSLMProvider(backend=TemplateSLMBackend()), is_default=True)

        cloud_key = self.secrets.get("model_api_key")
        if cloud_key:
            api_url = self.config.get("models.cloud.api_url", "https://api.anthropic.com/v1/messages")
            self.model_router.register(
                CloudModelProvider(name="cloud-default", api_url=api_url, api_key=cloud_key),
                is_default=True,
            )
        else:
            logger.warning(
                "no model_api_key configured — running in fully local/offline mode "
                "(run `python -m jarvis setup` to add one)"
            )

    def _wire_memory_and_skills(self) -> None:
        memory_path = self.data_dir / "memory.snapshot"
        skills_path = self.data_dir / "skills.snapshot"

        self.memory = MemoryStore.load(memory_path) if memory_path.exists() else MemoryStore()
        self.skills = (
            SkillsRegistry.load(skills_path) if skills_path.exists() else SkillsRegistry()
        )

        self._backup_schedulers = [
            BackupScheduler(
                snapshot_fn=self.memory.snapshot,
                backup_dir=self.data_dir / "backups" / "memory",
            ),
            BackupScheduler(
                snapshot_fn=self.skills.snapshot,
                backup_dir=self.data_dir / "backups" / "skills",
            ),
        ]

    def _wire_fast_response(self) -> None:
        self.fast_response = FastResponseAgent(slm=self.slm_router)

    def _wire_health_checks(self) -> None:
        def _model_router_check() -> HealthResult:
            statuses = self.model_router.list_models()
            if not statuses:
                return HealthResult("model_router", HealthState.UNHEALTHY, "no providers registered")
            if any(s.healthy and s.is_default for s in statuses):
                return HealthResult("model_router", HealthState.HEALTHY, f"{len(statuses)} provider(s)")
            return HealthResult("model_router", HealthState.DEGRADED, "no healthy default provider")

        def _mcp_gateway_check() -> HealthResult:
            return HealthResult("mcp_gateway", HealthState.HEALTHY, "gateway constructed")

        def _kill_switch_check() -> HealthResult:
            if self.kill_switch.is_tripped():
                return HealthResult("kill_switch", HealthState.DEGRADED, "tripped")
            return HealthResult("kill_switch", HealthState.HEALTHY, "armed")

        self.health.register("model_router", _model_router_check)
        self.health.register("mcp_gateway", _mcp_gateway_check)
        self.health.register("kill_switch", _kill_switch_check)

    def _wire_conversation_loop(self) -> None:
        assert self.memory is not None
        self.conversation = ConversationLoop(
            model_router=self.model_router,
            fast_response=self.fast_response,
            memory=self.memory,
            cost_tracker=self.cost_tracker,
            metrics=self.metrics,
            error_reporter=self.error_reporter,
        )

    def _wire_ui_server(self) -> None:
        configured_token = self.secrets.get("dashboard_auth_token")
        self.auth_token = configured_token or generate_token()
        if not configured_token:
            self.secrets.set("dashboard_auth_token", self.auth_token)

        # Phase 20 (§25): off by default (`security.multi_user_enabled`
        # unset) — an existing single-user install's dashboard behaves
        # exactly as before, with only the shared token gate. Turning
        # this on is an explicit opt-in, never something a config-file
        # upgrade silently switches on underneath an existing user.
        if bool(self.config.get("security.multi_user_enabled", False)):
            self.user_store = UserStore(path=self.data_dir / "users.json")
            self.sessions = SessionManager()
            logger.info(
                "multi-user mode enabled users=%d", len(self.user_store.list_users())
            )

        # Phase 29 (§25): theme/preset preferences always initialize —
        # cosmetic-only state, same "no external credential needed"
        # always-on shape Documents/Notes-Tasks (§21) already use. Chat
        # sessions only make sense once a real `ConversationLoop` exists
        # (mirrors `chat_enabled` below), so that manager is built lazily
        # right alongside it instead of unconditionally.
        self.preferences = UIPreferencesStore(path=self.data_dir / "preferences.json")
        self.chat_sessions: ChatSessionManager | None = None
        if self.conversation is not None:
            self.chat_sessions = ChatSessionManager(
                path=self.data_dir / "chat_sessions.json", conversation=self.conversation
            )

        self.ui_server = JarvisUIServer(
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
            conversation=self.conversation,
            auth_token=self.auth_token,
            user_store=self.user_store,
            sessions=self.sessions,
            preferences=self.preferences,
            host=str(self.config.get("ui.host", "127.0.0.1")),
            port=int(self.config.get("ui.port", 0)),
        )

    def _wire_api_adapter(self) -> None:
        hud_init_backend(
            kill_switch=self.kill_switch,
            confirmation_queue=self.confirmation_queue,
            mcp_gateway=self.mcp_gateway,
            health=self.health,
            metrics=self.metrics,
            conversation=self.conversation,
            memory=self.memory,
            skills=self.skills,
            model_router=self.model_router,
            input_indicator=self.input_indicator,
            permission_broker=self.permission_broker,
            preferences=self.preferences,
            auth_token=self.auth_token,
        )
        self.api_adapter_app = hud_api_app

        self.kill_switch.on_trip(lambda reason: asyncio.get_event_loop().create_task(
            broadcaster.broadcast(EventType.KILLSWITCH_TRIPPED, {"tripped": True, "reason": reason})
        ))

        # Wire confirmation queue events
        original_submit = self.confirmation_queue.submit
        def _submit_with_broadcast(**kwargs):
            record = original_submit(**kwargs)
            asyncio.get_event_loop().create_task(
                broadcaster.broadcast(EventType.CONFIRMATION_PENDING, {
                    "id": record.id,
                    "agent_id": record.agent_id,
                    "channel": record.channel,
                    "summary": record.summary,
                    "created_at": record.created_at,
                })
            )
            return record
        self.confirmation_queue.submit = _submit_with_broadcast  # type: ignore[method-assign]

    # -- lifecycle -------------------------------------------------------

    async def start(self) -> None:
        assert self.ui_server is not None
        self.ui_server.start()
        for scheduler in self._backup_schedulers:
            await scheduler.start()

        # Phase 31 — start FastAPI HUD adapter
        import uvicorn
        api_host = str(self.config.get("ui.host", "127.0.0.1"))
        api_port = int(self.config.get("ui.api_port", 8080))
        config = uvicorn.Config(hud_api_app, host=api_host, port=api_port, log_level="warning")
        server = uvicorn.Server(config)
        self.api_adapter = server
        self.api_adapter_task = asyncio.create_task(server.serve())

        logger.info(
            "JarvisApp started dashboard=%s api=%s:%s token=%s",
            self.ui_server.url,
            api_host,
            api_port,
            self.auth_token,
        )

    async def stop(self) -> None:
        for scheduler in self._backup_schedulers:
            await scheduler.stop()
        if self.memory is not None:
            self.memory.snapshot(self.data_dir / "memory.snapshot")
        if self.skills is not None:
            self.skills.snapshot(self.data_dir / "skills.snapshot")
        if self.ui_server is not None:
            self.ui_server.stop()
        if self.api_adapter is not None:
            self.api_adapter.should_exit = True
            if self.api_adapter_task is not None:
                try:
                    await asyncio.wait_for(self.api_adapter_task, timeout=5)
                except asyncio.TimeoutError:
                    self.api_adapter_task.cancel()
        logger.info("JarvisApp stopped cleanly — memory/skills snapshotted")

    async def run_forever(self, *, cli: bool = False) -> None:
        """Starts everything, then blocks until SIGINT/SIGTERM (or the CLI
        conversation loop exits), then shuts down cleanly. This is the
        method `python -m jarvis run` actually calls (§22.1's Definition
        of Done: the assembled system demonstrably starts, does
        something, and shuts down cleanly — not just "imports without
        error")."""
        await self.start()
        self._shutdown_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._shutdown_event.set)
            except (NotImplementedError, RuntimeError):
                pass  # e.g. Windows, or a signal handler already installed by a test runner

        try:
            if cli:
                assert self.conversation is not None
                await self.conversation.run_cli()
            else:
                await self._shutdown_event.wait()
        finally:
            await self.stop()
