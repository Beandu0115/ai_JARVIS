"""
MCP Gateway (Master Prompt §3, §10.1).

Every agent calls tools exclusively through its MCP session, which is
issued by this gateway. This is what makes the permission model
enforceable in one place instead of scattered across every agent's code
(§3, final bullet).

Never fail silently (§0.2): a denied call raises PermissionDenied; a tool
error propagates as ToolExecutionError. Neither is allowed to look like an
empty success.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from jarvis.security.permission_broker import PermissionBroker, Scope

logger = logging.getLogger("jarvis.mcp.gateway")


class ToolExecutionError(Exception):
    """A tool call passed the permission check but failed during execution."""


class MCPServer(Protocol):
    """Every MCP server (filesystem, email, shell, ...) implements this."""

    domain: str

    async def call(self, action: str, resource: str, **kwargs: Any) -> Any: ...


@dataclass
class ToolCallRecord:
    timestamp: float
    agent_id: str
    domain: str
    action: str
    resource: str
    allowed: bool
    error: str | None = None


class MCPGateway:
    """Authenticates agents to MCP servers, enforces scopes, logs every call."""

    def __init__(self, permission_broker: PermissionBroker):
        self._broker = permission_broker
        self._servers: dict[str, MCPServer] = {}
        self._call_log: list[ToolCallRecord] = []
        # Phase 28 (§25): optional post-call hooks, fired after every
        # *allowed* call is logged below. `WebhookDispatcher` (§28) is the
        # motivating use - "deliver an outbound webhook when a domain a
        # webhook is scoped to sees activity" - but this stays a generic
        # seam rather than webhook-specific, so nothing here has to import
        # the notifications layer (one-way dependency, same direction
        # every other security/gateway module already runs, §0.12). A
        # hook that raises is caught and logged, never allowed to break
        # the underlying tool call it's observing (§0.2 applied to a
        # side-channel: an observer's failure is not the call's failure).
        self._post_call_hooks: list[Callable[[ToolCallRecord], None]] = []

    def register_server(self, server: MCPServer) -> None:
        self._servers[server.domain] = server
        logger.info("mcp server registered domain=%s", server.domain)

    def register_post_call_hook(self, hook: Callable[[ToolCallRecord], None]) -> None:
        self._post_call_hooks.append(hook)

    def record_external_call(self, record: ToolCallRecord) -> None:
        """Appends a record to the *same* audit trail `call()` writes to,
        for activity that happens outside the normal agent-calls-a-domain
        path - currently only webhook deliveries (§28's Definition of
        Done: "no parallel logging path"). Never used to fabricate a
        record for a call that didn't really happen (§0.3 applies here
        too) - callers must pass the real outcome."""
        self._call_log.append(record)

    async def call(
        self,
        agent_id: str,
        domain: str,
        action: str,
        resource: str = "*",
        **kwargs: Any,
    ) -> Any:
        requested = Scope(domain=domain, action=action, resource=resource)
        allowed = self._broker.check(agent_id, requested)

        record = ToolCallRecord(
            timestamp=time.time(),
            agent_id=agent_id,
            domain=domain,
            action=action,
            resource=resource,
            allowed=allowed,
        )

        if not allowed:
            record.error = "permission_denied"
            self._call_log.append(record)
            from jarvis.security.permission_broker import PermissionDenied

            raise PermissionDenied(agent_id, requested)

        server = self._servers.get(domain)
        if server is None:
            record.error = "no_server_registered"
            self._call_log.append(record)
            raise ToolExecutionError(f"no MCP server registered for domain '{domain}'")

        try:
            # Forward the *caller-asserted* agent_id through to the server as
            # a kwarg too (in addition to being used for the scope check
            # above). Existing servers ignore it via **kwargs; Phase 7's
            # AutomationMCPServer needs it to tie an input-control session to
            # the agent that acquired it, without agents being able to spoof
            # it themselves - it always comes from the gateway's own
            # authenticated `agent_id` param, never from caller-supplied kwargs.
            result = await server.call(action, resource, agent_id=agent_id, **kwargs)
        except Exception as exc:
            record.error = str(exc)
            self._call_log.append(record)
            # Re-raise as a visible error - never swallow into an empty result (§0.2).
            raise ToolExecutionError(f"{domain}.{action} failed: {exc}") from exc

        self._call_log.append(record)
        for hook in self._post_call_hooks:
            try:
                hook(record)
            except Exception as exc:  # observer failure must never break the real call (§0.2)
                logger.warning("post-call hook raised, ignoring: %s", exc)
        return result

    def call_log(self) -> list[ToolCallRecord]:
        return list(self._call_log)
