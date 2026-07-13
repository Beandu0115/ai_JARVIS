"""
User accounts, admin privilege, and TOTP-based 2FA (Master Prompt §25 Phase 20).

Production gap this closes: JARVIS has always been single-user with one
shared dashboard token (`DashboardAuth`, Phase 13) — that answers "is this
request from the same machine/process owner" but has no concept of *who*,
and therefore no way to admin-gate a specific dangerous capability (shell
MCP, MCP-server management, backup/restore, API tokens, webhooks) without
gating the entire dashboard behind it. This module adds that "who" layer.

Deliberately not a new dependency: password hashing uses stdlib
`hashlib.pbkdf2_hmac`, and 2FA is a from-scratch RFC 6238 (TOTP) / RFC 4226
(HOTP) implementation against Python's own `hmac`/`hashlib` — no `bcrypt`,
no `pyotp`. Both are small enough to implement correctly against the RFC
text directly, and §0.8 says a second dependency earns its place with
profiling/necessity evidence, not convenience; there's no such trigger
here. Any standard authenticator app (Google Authenticator, Authy, etc.)
interoperates with this because it's the same standard, not a JARVIS-only
scheme.

Persistence reuses the same atomic-write + rotating-`.bak` pattern used
throughout this codebase (`SecretsStore`, `LocalVectorStore`) rather than
inventing new persistence tech (§0.12) — a single JSON file is the right
size for what is, even in a "multi-user" install, a handful of accounts.

Zero-config default: if no `users.json` file is ever created (the
existing single-token `DashboardAuth` flow, untouched), `UserStore` simply
starts with an empty user list — multi-user mode is opt-in, never forced
on an existing single-user install (§0.9).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets as _secrets_module
import stat
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger("jarvis.security.users")

_PBKDF2_ALGO = "sha256"
_PBKDF2_ITERATIONS = 310_000  # OWASP-recommended floor for PBKDF2-SHA256 as of this writing

_TOTP_STEP_SECONDS = 30
_TOTP_DIGITS = 6
_TOTP_WINDOW = 1  # accept ±1 step (±30s) of authenticator/server clock drift


# -- typed exceptions (§0.2: every failure mode gets its own type, never a
#    bare KeyError/ValueError or a silently-swallowed False) -------------


class UsersStoreCorruptedError(Exception):
    """Both the primary and backup on-disk user snapshots are unusable.
    Mirrors `jarvis.memory.exceptions.MemoryStoreCorruptedError`'s
    reasoning exactly — "no users configured yet" and "the store is
    unreadable" must never look the same to a caller."""


class UserAlreadyExistsError(Exception):
    def __init__(self, username: str):
        self.username = username
        super().__init__(f"user '{username}' already exists")


class UserNotFoundError(Exception):
    def __init__(self, identifier: str):
        self.identifier = identifier
        super().__init__(f"no such user: {identifier}")


class InvalidCredentialsError(Exception):
    """Wrong username and/or password. Deliberately does not say which
    half was wrong — same reasoning as never confirming which of two
    secrets failed a comparison."""


class TOTPRequiredError(Exception):
    """The account has 2FA enabled and no code was supplied. Distinct from
    `InvalidTOTPCodeError` so a caller (e.g. the dashboard login form) can
    prompt for a code rather than reject the login outright."""


class InvalidTOTPCodeError(Exception):
    """The supplied TOTP code is wrong, expired, or has already been used
    once (replay) — see `UserStore._verify_totp_code`."""


# -- password hashing ------------------------------------------------------


def _hash_password(password: str, *, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac(
        _PBKDF2_ALGO, password.encode("utf-8"), salt, _PBKDF2_ITERATIONS
    )
    return (
        f"pbkdf2_sha256${_PBKDF2_ITERATIONS}$"
        f"{base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"
    )


def _verify_password(password: str, encoded: str) -> bool:
    try:
        algo, iterations, salt_b64, digest_b64 = encoded.split("$")
        if algo != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
    except ValueError:
        return False
    candidate = hashlib.pbkdf2_hmac(
        _PBKDF2_ALGO, password.encode("utf-8"), salt, int(iterations)
    )
    # constant-time compare — same reasoning as DashboardAuth's token check
    return hmac.compare_digest(candidate, expected)


# -- TOTP (RFC 6238 / RFC 4226), stdlib only --------------------------------


def generate_totp_secret() -> str:
    """160 bits of entropy, base32-encoded (unpadded) — the conventional
    shape an authenticator app expects when a person types or scans it."""
    return base64.b32encode(os.urandom(20)).decode("ascii").rstrip("=")


def _hotp(secret_b32: str, counter: int) -> str:
    padded = secret_b32 + "=" * (-len(secret_b32) % 8)
    key = base64.b32decode(padded, casefold=True)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    truncated = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(truncated % (10**_TOTP_DIGITS)).zfill(_TOTP_DIGITS)


def current_totp_code(secret_b32: str, *, at: float | None = None) -> str:
    """Convenience for enrollment UIs / tests — the code a real
    authenticator app would show right now for this secret."""
    counter = int((at if at is not None else time.time()) // _TOTP_STEP_SECONDS)
    return _hotp(secret_b32, counter)


# -- the User model ----------------------------------------------------------


@dataclass
class User:
    user_id: str
    username: str
    password_hash: str
    is_admin: bool = False
    totp_secret: str | None = None
    totp_enabled: bool = False
    created_at: float = field(default_factory=time.time)
    # Replay guard: the last TOTP counter step accepted for this user.
    # Never serialized as anything but an int/None — a reused or
    # earlier-than-last-accepted code must always fail (§0.2 applied to
    # 2FA: a code that "works" twice is a silent security failure).
    _last_totp_counter: int | None = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict:
        return {
            "user_id": self.user_id,
            "username": self.username,
            "password_hash": self.password_hash,
            "is_admin": self.is_admin,
            "totp_secret": self.totp_secret,
            "totp_enabled": self.totp_enabled,
            "created_at": self.created_at,
            "last_totp_counter": self._last_totp_counter,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "User":
        user = cls(
            user_id=data["user_id"],
            username=data["username"],
            password_hash=data["password_hash"],
            is_admin=bool(data.get("is_admin", False)),
            totp_secret=data.get("totp_secret"),
            totp_enabled=bool(data.get("totp_enabled", False)),
            created_at=float(data.get("created_at", time.time())),
        )
        user._last_totp_counter = data.get("last_totp_counter")
        return user


class UserStore:
    """Get/create/authenticate users, backed by a single atomically-written
    JSON file with a rotating `.bak` copy (same corruption-safety shape as
    `SecretsStore`'s file fallback and `LocalVectorStore`'s snapshot)."""

    def __init__(self, *, path: str | Path) -> None:
        self._path = Path(path)
        self._backup_path = Path(str(path) + ".bak")
        self._users: dict[str, User] = {}
        self._by_username: dict[str, str] = {}
        self._load()

    # -- persistence ---------------------------------------------------

    def _load(self) -> None:
        if not self._path.exists():
            return  # fresh/single-user install — an empty store is legitimate, not corrupt
        try:
            self._load_from(self._path)
            return
        except (json.JSONDecodeError, OSError, KeyError, ValueError) as exc:
            logger.warning("primary users store unreadable (%s); trying backup", exc)
        if self._backup_path.exists():
            try:
                self._load_from(self._backup_path)
                logger.warning("recovered users store from backup copy")
                return
            except (json.JSONDecodeError, OSError, KeyError, ValueError) as exc:
                raise UsersStoreCorruptedError(
                    f"both primary and backup users store are unreadable: {exc}"
                ) from exc
        raise UsersStoreCorruptedError(
            "primary users store is unreadable and no backup copy exists"
        )

    def _load_from(self, path: Path) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        users = {entry["user_id"]: User.from_dict(entry) for entry in data.get("users", [])}
        self._users = users
        self._by_username = {u.username: u.user_id for u in users.values()}

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._path.exists():
            # Rotate the last known-good file to `.bak` *before* writing the
            # new one, so a crash mid-write always leaves one fully valid
            # file on disk — same ordering `memory/backup.py` uses.
            self._backup_path.write_bytes(self._path.read_bytes())
        payload = json.dumps(
            {"users": [u.to_dict() for u in self._users.values()]}, indent=2
        )
        tmp_path = Path(str(self._path) + ".tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self._path)  # atomic on POSIX and Windows
        try:
            os.chmod(self._path, stat.S_IRUSR | stat.S_IWUSR)  # 0600 — holds password hashes
        except OSError:
            logger.warning("could not restrict permissions on %s", self._path)

    # -- CRUD ------------------------------------------------------------

    def create_user(self, username: str, password: str, *, is_admin: bool = False) -> User:
        if username in self._by_username:
            raise UserAlreadyExistsError(username)
        user = User(
            user_id=_secrets_module.token_hex(16),
            username=username,
            password_hash=_hash_password(password),
            is_admin=is_admin,
        )
        self._users[user.user_id] = user
        self._by_username[username] = user.user_id
        self._save()
        logger.info("user created username=%s admin=%s", username, is_admin)
        return user

    def get_user(self, user_id: str) -> User:
        try:
            return self._users[user_id]
        except KeyError:
            raise UserNotFoundError(user_id) from None

    def get_by_username(self, username: str) -> User:
        user_id = self._by_username.get(username)
        if user_id is None:
            raise UserNotFoundError(username)
        return self._users[user_id]

    def list_users(self) -> list[User]:
        return list(self._users.values())

    def set_admin(self, user_id: str, is_admin: bool) -> None:
        self.get_user(user_id).is_admin = is_admin
        self._save()

    def delete_user(self, user_id: str) -> None:
        user = self.get_user(user_id)
        del self._users[user_id]
        self._by_username.pop(user.username, None)
        self._save()

    # -- 2FA enrollment ----------------------------------------------------

    def enroll_totp(self, user_id: str) -> str:
        """Generates and stores a new secret but leaves `totp_enabled`
        False — enrollment only becomes active once a real code is
        verified against it via `confirm_totp_enrollment`, so a typo'd
        authenticator-app scan can never silently lock an account out."""
        user = self.get_user(user_id)
        user.totp_secret = generate_totp_secret()
        user.totp_enabled = False
        user._last_totp_counter = None
        self._save()
        return user.totp_secret

    def confirm_totp_enrollment(self, user_id: str, code: str) -> None:
        user = self.get_user(user_id)
        if user.totp_secret is None:
            raise InvalidTOTPCodeError("no TOTP enrollment in progress for this user")
        if not self._verify_totp_code(user, code):
            raise InvalidTOTPCodeError("code does not match the enrollment secret")
        user.totp_enabled = True
        self._save()

    def disable_totp(self, user_id: str) -> None:
        user = self.get_user(user_id)
        user.totp_secret = None
        user.totp_enabled = False
        user._last_totp_counter = None
        self._save()

    def _verify_totp_code(self, user: User, code: str) -> bool:
        if not user.totp_secret or not code:
            return False
        now_counter = int(time.time() // _TOTP_STEP_SECONDS)
        for offset in range(-_TOTP_WINDOW, _TOTP_WINDOW + 1):
            counter = now_counter + offset
            if user._last_totp_counter is not None and counter <= user._last_totp_counter:
                continue  # replay protection — never accept an already-used/earlier step
            if hmac.compare_digest(_hotp(user.totp_secret, counter), code):
                user._last_totp_counter = counter
                return True
        return False

    # -- login -------------------------------------------------------------

    def authenticate(self, username: str, password: str, *, totp_code: str | None = None) -> User:
        """Full login check. Raises a specific typed error at whichever
        stage fails (§0.2) rather than one generic "login failed" — a
        caller (e.g. the dashboard) uses the distinction to know whether
        to prompt for a 2FA code or reject outright."""
        try:
            user = self.get_by_username(username)
        except UserNotFoundError:
            # Still run a dummy hash so "no such user" and "wrong password"
            # take the same amount of time — same timing-side-channel
            # reasoning as DashboardAuth's constant-time token compare.
            _hash_password(password)
            raise InvalidCredentialsError() from None

        if not _verify_password(password, user.password_hash):
            raise InvalidCredentialsError()

        if user.totp_enabled:
            if not totp_code:
                raise TOTPRequiredError()
            if not self._verify_totp_code(user, totp_code):
                raise InvalidTOTPCodeError()
            self._save()  # persist the updated replay-guard counter

        return user
