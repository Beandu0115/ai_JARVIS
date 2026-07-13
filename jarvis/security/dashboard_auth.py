"""
Dashboard auth (Master Prompt §22.9, Phase 13).

Production-readiness gap this closes: `ui/server.py` binds to
`127.0.0.1` only, which is a reasonable default for a single-user
machine — but the dashboard can approve/reject pending confirmations and
trip/reset the kill switch (§14) with *zero* authentication beyond that
network binding. Any other local user/process on the same machine, or a
future §11 "primary surface" that binds wider than localhost, needs at
least a shared-secret token.

Deliberately not a full auth system (no accounts, no sessions, no
password hashing — §0.9: this is a single-user local tool, not a
multi-tenant service; that's a real future trigger, not a day-one need).
A single random token, generated at boot if not already configured,
checked with a constant-time comparison so a timing side-channel can't
leak it byte by byte, is the right-sized answer to "can a request prove
it's the same person who started this process."
"""
from __future__ import annotations

import hmac
import logging
import secrets as _secrets_module

logger = logging.getLogger("jarvis.security.dashboard_auth")

_TOKEN_QUERY_PARAM = "token"
_AUTH_HEADER = "Authorization"
_BEARER_PREFIX = "Bearer "


def generate_token() -> str:
    """URL-safe, 256 bits of entropy — safe to pass as a query param in a
    localhost URL a person pastes into a browser."""
    return _secrets_module.token_urlsafe(32)


class DashboardAuth:
    """`token=None` disables auth entirely (the historical, still-default
    behavior for a plain localhost dashboard — see `ui/server.py`'s
    `auth_token` constructor param) — this class is opt-in, not a breaking
    change to every existing caller/test of `JarvisUIServer`."""

    def __init__(self, token: str | None) -> None:
        self._token = token

    @property
    def enabled(self) -> bool:
        return self._token is not None

    @property
    def token(self) -> str | None:
        """Only meaningful for building outgoing URLs (see
        `ui/dashboard.py`'s `_with_token`) - never logged, never rendered
        as visible page text."""
        return self._token

    def is_authorized(self, *, header: str | None, query_token: str | None) -> bool:
        if not self.enabled:
            return True

        presented = query_token
        if presented is None and header is not None and header.startswith(_BEARER_PREFIX):
            presented = header[len(_BEARER_PREFIX) :]

        if presented is None:
            return False

        # constant-time compare — never a plain `==` on a secret (§9 spirit:
        # the security layer holds itself to the same bar it holds agents to)
        return hmac.compare_digest(presented, self._token)  # type: ignore[arg-type]
