"""
Permission broker (Master Prompt §10.1).

Every MCP tool call, from any agent, passes through here before it executes.
No agent — including a future Planner/Orchestrator — ever gets blanket
system access. Grants are explicit, scoped strings like:

    "filesystem:read:/home/user/project"
    "filesystem:write:/home/user/project"
    "shell:run:/home/user/project"

A scope check is a prefix/domain match, not a free-text match — see
`Scope.matches` for the exact semantics.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

logger = logging.getLogger("jarvis.security.permission_broker")


# Domains that already map to real-world-harm capability (§0.7, §10) —
# gated behind a dashboard user's admin flag (Phase 20, §25) on top of the
# existing per-agent scope check below. A plain set, not re-exported from
# `jarvis.security.users`, so this module keeps zero import dependency on
# the user/session layer — the dependency runs one way, same direction
# every other security-layer module already depends on this one, never
# the reverse.
ADMIN_ONLY_DOMAINS: frozenset[str] = frozenset(
    {"shell", "mcp_management", "backup", "api_tokens", "webhooks", "remote_model_serving"}
)


class _HasAdminFlag(Protocol):
    """Structural type for `enforce_for_user` — any object with these two
    attributes works (duck-typed), so this module never has to import
    `jarvis.security.users.User` directly."""

    user_id: str
    is_admin: bool


class PermissionDenied(Exception):
    """Raised when an agent attempts a tool call outside its granted scope."""

    def __init__(self, agent_id: str, requested: "Scope"):
        self.agent_id = agent_id
        self.requested = requested
        super().__init__(f"agent '{agent_id}' denied scope '{requested}'")


class AdminPrivilegeRequiredError(Exception):
    """Raised by `enforce_for_user` when a non-admin user's request maps to
    an admin-only domain. Distinct from `PermissionDenied` (§0.2: a
    scope-mismatch and a privilege-mismatch are different failures with
    different remedies — "grant a scope" vs. "ask an admin") so a caller
    like the dashboard can render the right message for each."""

    def __init__(self, user_id: str, requested: "Scope"):
        self.user_id = user_id
        self.requested = requested
        super().__init__(
            f"user '{user_id}' is not an admin — domain '{requested.domain}' requires admin privilege"
        )


@dataclass(frozen=True)
class Scope:
    """A single capability, e.g. domain='filesystem', action='write', resource='/proj'."""

    domain: str
    action: str
    resource: str = "*"

    def __str__(self) -> str:
        return f"{self.domain}:{self.action}:{self.resource}"

    def matches(self, granted: "Scope") -> bool:
        """Does `granted` cover this requested scope?"""
        if granted.domain != self.domain or granted.action != self.action:
            return False
        if granted.resource == "*":
            return True
        if self.resource == "*":
            # A wildcard *request* is never satisfied by a non-wildcard grant.
            return False
        try:
            req_path = Path(self.resource).resolve()
            grant_path = Path(granted.resource).resolve()
            return req_path == grant_path or grant_path in req_path.parents
        except (OSError, ValueError):
            return self.resource == granted.resource


@dataclass
class AuditRecord:
    timestamp: float
    agent_id: str
    scope: str
    allowed: bool


class PermissionBroker:
    """Grants scopes to agents and checks every tool call against them."""

    def __init__(self) -> None:
        self._grants: dict[str, list[Scope]] = {}
        self._audit_log: list[AuditRecord] = []

    def grant(self, agent_id: str, scope: Scope) -> None:
        self._grants.setdefault(agent_id, []).append(scope)
        logger.info("permission granted agent=%s scope=%s", agent_id, scope)

    def revoke_all(self, agent_id: str) -> None:
        self._grants.pop(agent_id, None)

    def check(self, agent_id: str, requested: Scope) -> bool:
        granted_scopes = self._grants.get(agent_id, [])
        allowed = any(requested.matches(g) for g in granted_scopes)
        self._audit_log.append(
            AuditRecord(time.time(), agent_id, str(requested), allowed)
        )
        if not allowed:
            logger.warning(
                "permission denied agent=%s requested=%s", agent_id, requested
            )
        return allowed

    def enforce(self, agent_id: str, requested: Scope) -> None:
        """Like check(), but raises instead of returning False. Use this at call sites."""
        if not self.check(agent_id, requested):
            raise PermissionDenied(agent_id, requested)

    def enforce_for_user(
        self, *, user: "_HasAdminFlag", agent_id: str, requested: Scope
    ) -> None:
        """Phase 20 (§25): the human-privilege half of a request, checked
        *before* falling through to the existing per-agent scope check —
        reuses `PermissionBroker` as the single enforcement point (§0.12)
        rather than a second authorization layer living somewhere else.
        A non-admin user's request to an admin-only domain never reaches
        `enforce()` at all, and is logged to the same audit trail as a
        denied scope so the dashboard's audit view shows one unified
        history, not two."""
        if requested.domain in ADMIN_ONLY_DOMAINS and not getattr(user, "is_admin", False):
            user_id = getattr(user, "user_id", "<unknown>")
            self._audit_log.append(AuditRecord(time.time(), agent_id, str(requested), False))
            logger.warning(
                "admin privilege required user=%s domain=%s agent=%s",
                user_id,
                requested.domain,
                agent_id,
            )
            raise AdminPrivilegeRequiredError(user_id, requested)
        self.enforce(agent_id, requested)

    def audit_log(self) -> list[AuditRecord]:
        return list(self._audit_log)
