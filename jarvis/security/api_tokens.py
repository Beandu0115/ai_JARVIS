"""
API tokens (Master Prompt Phase 28, §25).

Per-integration API tokens, gated behind Phase 20's admin privilege
(`api_tokens` is already in `permission_broker.ADMIN_ONLY_DOMAINS`, §10.1),
each scoped to specific MCP domains reusing the exact same
`Scope`/`PermissionBroker` vocabulary every agent call already goes
through (§10.1) rather than inventing a second authorization scheme.
Every token is individually revocable, and revocation takes effect on the
very next call — there is no cache or grace period to go stale (§0.2: a
revoked token that still works for a while is a silent security failure,
not a performance optimization).

Persistence reuses the exact atomic-write + rotating-`.bak` pattern
`UserStore` already uses (§0.12: a new persistence subsystem earns its
place by reusing what's already bulletproof) — a handful of tokens is the
right size for a single JSON file, not a new database.

A token's *scope* is enforced here (`APITokenStore.check`); a token's
*call* still goes through the normal `MCPGateway`/`PermissionBroker` path
once translated to an agent id (see `token_agent_id`) — this module never
becomes a second, parallel place a call can be allowed through (§10.1's
single-enforcement-point rule applies to token-authenticated calls too).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets as _secrets_module
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger("jarvis.security.api_tokens")

_TOKEN_PREFIX = "jarvis_at_"


class APITokenStoreCorruptedError(Exception):
    """Both the primary and backup on-disk token snapshots are unusable.
    Same "empty is not corrupt" reasoning as `UsersStoreCorruptedError`."""


class APITokenNotFoundError(Exception):
    def __init__(self, token_id: str):
        self.token_id = token_id
        super().__init__(f"no such API token: {token_id}")


class InvalidAPITokenError(Exception):
    """The presented token string doesn't match any live (non-revoked)
    token. Deliberately doesn't distinguish "never existed" from "revoked"
    or "expired" to a caller presenting a bad token — same don't-leak-why
    reasoning as `InvalidCredentialsError`."""


class APITokenDomainDeniedError(Exception):
    """A token was valid but not scoped to the requested MCP domain —
    distinct from `InvalidAPITokenError` (§0.2: "who are you" and "what
    are you allowed to touch" are different failures) so a caller can
    render the right message for each."""

    def __init__(self, token_id: str, domain: str):
        self.token_id = token_id
        self.domain = domain
        super().__init__(f"token '{token_id}' is not scoped to domain '{domain}'")


def _hash_token(raw_token: str) -> str:
    # Tokens are high-entropy (256 bits) bearer secrets, same class of
    # value as a password — never stored in plaintext, same as
    # `users.py`'s password hashing. A fast hash (sha256) is fine here
    # (unlike a low-entropy password) because the token space is far too
    # large to brute-force, matching how e.g. GitHub/Stripe hash their own
    # high-entropy API tokens.
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


@dataclass
class APIToken:
    token_id: str
    name: str
    token_hash: str
    domains: tuple[str, ...]
    created_by_user_id: str
    created_at: float = field(default_factory=time.time)
    revoked: bool = False
    revoked_at: float | None = None
    last_used_at: float | None = None

    def to_dict(self) -> dict:
        return {
            "token_id": self.token_id,
            "name": self.name,
            "token_hash": self.token_hash,
            "domains": list(self.domains),
            "created_by_user_id": self.created_by_user_id,
            "created_at": self.created_at,
            "revoked": self.revoked,
            "revoked_at": self.revoked_at,
            "last_used_at": self.last_used_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "APIToken":
        return cls(
            token_id=data["token_id"],
            name=data["name"],
            token_hash=data["token_hash"],
            domains=tuple(data.get("domains", [])),
            created_by_user_id=data.get("created_by_user_id", "<unknown>"),
            created_at=float(data.get("created_at", time.time())),
            revoked=bool(data.get("revoked", False)),
            revoked_at=data.get("revoked_at"),
            last_used_at=data.get("last_used_at"),
        )


def token_agent_id(token_id: str) -> str:
    """The `agent_id` a token-authenticated call is attributed to in the
    gateway's own audit trail (§10.5) — a stable, readable namespace
    (`api_token.<id>`) distinct from every human dashboard session
    (`user.<id>`) and every internal agent (`agent.*`), so
    `gateway.call_log()` can always tell the three apart without a fourth,
    parallel logging path (§28's Definition of Done: no parallel audit
    trail)."""
    return f"api_token.{token_id}"


class APITokenStore:
    """Create/list/revoke API tokens, backed by a single atomically-written
    JSON file with a rotating `.bak` copy — identical shape to
    `UserStore` (§0.12)."""

    def __init__(self, *, path: str | Path) -> None:
        self._path = Path(path)
        self._backup_path = Path(str(path) + ".bak")
        self._tokens: dict[str, APIToken] = {}
        self._load()

    # -- persistence ---------------------------------------------------

    def _load(self) -> None:
        if not self._path.exists():
            return  # no tokens issued yet — legitimate, not corrupt
        try:
            self._load_from(self._path)
            return
        except (json.JSONDecodeError, OSError, KeyError, ValueError) as exc:
            logger.warning("primary API token store unreadable (%s); trying backup", exc)
        if self._backup_path.exists():
            try:
                self._load_from(self._backup_path)
                logger.warning("recovered API token store from backup copy")
                return
            except (json.JSONDecodeError, OSError, KeyError, ValueError) as exc:
                raise APITokenStoreCorruptedError(
                    f"both primary and backup API token store are unreadable: {exc}"
                ) from exc
        raise APITokenStoreCorruptedError(
            "primary API token store is unreadable and no backup copy exists"
        )

    def _load_from(self, path: Path) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        self._tokens = {
            entry["token_id"]: APIToken.from_dict(entry) for entry in data.get("tokens", [])
        }

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._path.exists():
            self._backup_path.write_bytes(self._path.read_bytes())
        payload = json.dumps({"tokens": [t.to_dict() for t in self._tokens.values()]}, indent=2)
        tmp_path = Path(str(self._path) + ".tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self._path)  # atomic on POSIX and Windows
        try:
            os.chmod(self._path, stat.S_IRUSR | stat.S_IWUSR)  # 0600 — holds token hashes
        except OSError:
            logger.warning("could not restrict permissions on %s", self._path)

    # -- issuance / lifecycle -------------------------------------------

    def create_token(
        self, *, name: str, domains: list[str], created_by_user_id: str
    ) -> tuple[APIToken, str]:
        """Returns `(record, raw_token)`. `raw_token` is shown to the
        caller exactly once — only its hash is ever persisted, same
        one-time-reveal shape as `UserStore.enroll_totp`'s secret."""
        if not domains:
            raise ValueError("a token must be scoped to at least one MCP domain")
        raw_token = _TOKEN_PREFIX + _secrets_module.token_urlsafe(32)
        record = APIToken(
            token_id=_secrets_module.token_hex(12),
            name=name,
            token_hash=_hash_token(raw_token),
            domains=tuple(domains),
            created_by_user_id=created_by_user_id,
        )
        self._tokens[record.token_id] = record
        self._save()
        logger.info(
            "api token created id=%s name=%s domains=%s by=%s",
            record.token_id, name, domains, created_by_user_id,
        )
        return record, raw_token

    def revoke(self, token_id: str) -> None:
        token = self.get(token_id)
        token.revoked = True
        token.revoked_at = time.time()
        self._save()
        logger.info("api token revoked id=%s", token_id)

    def get(self, token_id: str) -> APIToken:
        try:
            return self._tokens[token_id]
        except KeyError:
            raise APITokenNotFoundError(token_id) from None

    def list_tokens(self) -> list[APIToken]:
        return list(self._tokens.values())

    # -- authentication / scope check ------------------------------------

    def authenticate(self, raw_token: str) -> APIToken:
        """Looks up a presented bearer token. Raises `InvalidAPITokenError`
        for anything that isn't a live, non-revoked token — never returns
        a partial/expired match silently (§0.2). Revocation is checked
        fresh against the in-memory store on *every* call, not cached, so
        a revoke made mid-session is visible on the very next call — the
        exact "no grace-period bug" bar Phase 28's Definition of Done
        calls out."""
        presented_hash = _hash_token(raw_token)
        for token in self._tokens.values():
            if token.revoked:
                continue
            # constant-time compare — same timing-side-channel reasoning
            # as `DashboardAuth`/`UserStore`'s own secret comparisons.
            if hmac.compare_digest(token.token_hash, presented_hash):
                token.last_used_at = time.time()
                self._save()
                return token
        raise InvalidAPITokenError("no matching, non-revoked API token")

    def check_domain(self, token: APIToken, domain: str) -> None:
        """Raises `APITokenDomainDeniedError` if `token` isn't scoped to
        `domain`. Kept as an explicit second step (rather than folded into
        `authenticate`) so a caller can authenticate once and then check
        several domains for the same request without re-hashing/re-scanning."""
        if domain not in token.domains:
            raise APITokenDomainDeniedError(token.token_id, domain)
