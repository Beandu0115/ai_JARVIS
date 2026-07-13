"""
Dashboard login sessions (Master Prompt §25 Phase 20).

Deliberately in-memory only, matching §0.9's "don't build infrastructure
before the trigger is real" — a single-process local dashboard doesn't
need a distributed session store. Sessions do not survive a process
restart, the same posture `ConfirmationQueue`'s pending-action list
already has, and simply means a person logs back in after a restart.
"""
from __future__ import annotations

import logging
import secrets as _secrets_module
import time

logger = logging.getLogger("jarvis.security.sessions")

_DEFAULT_TTL_SECONDS = 12 * 60 * 60  # 12 hours


class SessionNotFoundError(Exception):
    """Raised for a missing *or* expired session token. The two cases are
    deliberately not distinguished to the caller — same "don't leak which
    half failed" reasoning `InvalidCredentialsError` already applies to
    login itself."""


class SessionManager:
    def __init__(self, *, ttl_seconds: float = _DEFAULT_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._sessions: dict[str, tuple[str, float]] = {}  # token -> (user_id, expires_at)

    def create(self, user_id: str) -> str:
        token = _secrets_module.token_urlsafe(32)
        self._sessions[token] = (user_id, time.time() + self._ttl)
        logger.info("session created user=%s", user_id)
        return token

    def resolve(self, token: str) -> str:
        """Returns the owning user_id, or raises `SessionNotFoundError` for
        a missing/expired/revoked token — never returns None (§0.2)."""
        entry = self._sessions.get(token)
        if entry is None:
            raise SessionNotFoundError(token)
        user_id, expires_at = entry
        if time.time() >= expires_at:
            del self._sessions[token]
            raise SessionNotFoundError(token)
        return user_id

    def revoke(self, token: str) -> None:
        self._sessions.pop(token, None)

    def revoke_all_for_user(self, user_id: str) -> None:
        for token, (uid, _expires_at) in list(self._sessions.items()):
            if uid == user_id:
                del self._sessions[token]
