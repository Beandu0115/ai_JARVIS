"""
Themes, presets, and multi-session chat (Master Prompt Phase 29, §25).

Explicitly the lowest-priority, lowest-risk phase in the §25 queue —
cosmetic/UX-only additions to the dashboard that touch none of the
agent/security/model-routing kernel (§29's own scope note). This module
adds two independent pieces:

  - `UIPreferencesStore`: a person's chosen theme, plus named
    prompt/model presets (e.g. "daily standup summary" -> a saved prompt
    text and preferred model name).
  - `ChatSessionManager`: multiple concurrent, independently-named chat
    transcripts, all still routed through the one already-tested
    `ConversationLoop` (§22.2) — this module adds *bookkeeping* around
    which transcript a turn belongs to, never a second conversation-
    handling code path.

Both persist using the exact atomic-write + rotating-`.bak` pattern
`UserStore`/`APITokenStore` already use (§0.12) — §29's own Definition of
Done calls out "the existing corruption-safe atomic-write pattern... not
a new ad hoc JSON-dump path" by name, so this module reuses the same
three-line save shape rather than introducing a fourth copy of it.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from jarvis.boot.conversation import ConversationLoop, TurnResult

logger = logging.getLogger("jarvis.ui.preferences")

VALID_THEMES: frozenset[str] = frozenset({"light", "dark", "system"})
_DEFAULT_THEME = "system"


# -- shared atomic-write helper ---------------------------------------------
#
# Every store in this module (and `UserStore`/`APITokenStore`/
# `WebhookRegistry` before it) repeats the same three steps: rotate the
# last good file to `.bak`, write the new payload to a `.tmp` path, then
# `os.replace` it into place atomically. Factored out once here so a
# fourth near-identical copy doesn't appear in *this* phase (§0.4 - no
# god-files, but also no needless duplication of an already-bulletproofed
# thirty lines).


def _atomic_write_json(path: Path, backup_path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup_path.write_bytes(path.read_bytes())
    tmp_path = Path(str(path) + ".tmp")
    tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)  # atomic on POSIX and Windows
    # Unlike `UserStore`/`APITokenStore`/`WebhookRegistry`, this file
    # holds no passwords/token hashes/signing secrets — themes, preset
    # prompts, and chat transcripts are not secrets, so no 0600
    # restriction is applied here (that chmod call is specific to the
    # security-layer stores that actually hold credential material).


def _load_json_with_backup_fallback(path: Path, backup_path: Path, *, corrupted_error: type[Exception]) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("primary store unreadable (%s); trying backup", exc)
    if backup_path.exists():
        try:
            data = json.loads(backup_path.read_text(encoding="utf-8"))
            logger.warning("recovered store from backup copy: %s", path)
            return data
        except (json.JSONDecodeError, OSError) as exc:
            raise corrupted_error(
                f"both primary and backup store are unreadable: {exc}"
            ) from exc
    raise corrupted_error("primary store is unreadable and no backup copy exists")


# -- themes + presets ---------------------------------------------------


class UIPreferencesStoreCorruptedError(Exception):
    """Both the primary and backup on-disk preferences snapshots are
    unusable. Same "empty is not corrupt" reasoning as
    `UsersStoreCorruptedError`."""


class PresetNotFoundError(Exception):
    def __init__(self, preset_name: str):
        self.preset_name = preset_name
        super().__init__(f"no such preset: {preset_name}")


class InvalidThemeError(Exception):
    def __init__(self, theme: str):
        self.theme = theme
        super().__init__(f"invalid theme '{theme}' (known: {sorted(VALID_THEMES)})")


@dataclass
class Preset:
    name: str
    prompt: str
    model: str | None = None
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "name": self.name, "prompt": self.prompt, "model": self.model,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Preset":
        return cls(
            name=data["name"], prompt=data["prompt"], model=data.get("model"),
            created_at=float(data.get("created_at", time.time())),
        )


class UIPreferencesStore:
    """A single person's (or, in single-user mode, the install's) theme
    choice and named prompt/model presets. One JSON file, atomically
    written — the right size for a handful of settings, same "don't
    invent a new persistence technology" reasoning §0.12 already applied
    to `MemoryStore`/`SkillsRegistry`."""

    def __init__(self, *, path: str | Path) -> None:
        self._path = Path(path)
        self._backup_path = Path(str(path) + ".bak")
        self._theme: str = _DEFAULT_THEME
        self._presets: dict[str, Preset] = {}
        self._load()

    def _load(self) -> None:
        data = _load_json_with_backup_fallback(
            self._path, self._backup_path, corrupted_error=UIPreferencesStoreCorruptedError
        )
        self._theme = data.get("theme", _DEFAULT_THEME)
        self._presets = {
            entry["name"]: Preset.from_dict(entry) for entry in data.get("presets", [])
        }

    def _save(self) -> None:
        _atomic_write_json(
            self._path, self._backup_path,
            {"theme": self._theme, "presets": [p.to_dict() for p in self._presets.values()]},
        )

    # -- theme -----------------------------------------------------------

    @property
    def theme(self) -> str:
        return self._theme

    def set_theme(self, theme: str) -> None:
        if theme not in VALID_THEMES:
            raise InvalidThemeError(theme)
        self._theme = theme
        self._save()
        logger.info("dashboard theme set theme=%s", theme)

    # -- presets -----------------------------------------------------------

    def save_preset(self, name: str, *, prompt: str, model: str | None = None) -> Preset:
        """Create-or-overwrite by name — saving a preset with an existing
        name is an intentional update, not a duplicate-name error; a
        person re-saving "daily standup summary" after tweaking the
        wording expects it to just update in place."""
        preset = Preset(name=name, prompt=prompt, model=model)
        self._presets[name] = preset
        self._save()
        return preset

    def get_preset(self, name: str) -> Preset:
        try:
            return self._presets[name]
        except KeyError:
            raise PresetNotFoundError(name) from None

    def delete_preset(self, name: str) -> None:
        if name not in self._presets:
            raise PresetNotFoundError(name)
        del self._presets[name]
        self._save()

    def list_presets(self) -> list[Preset]:
        return list(self._presets.values())


# -- multi-session chat ---------------------------------------------------


class ChatSessionStoreCorruptedError(Exception):
    """Both the primary and backup on-disk chat-session snapshots are
    unusable."""


class ChatSessionNotFoundError(Exception):
    def __init__(self, session_id: str):
        self.session_id = session_id
        super().__init__(f"no such chat session: {session_id}")


@dataclass
class ChatMessage:
    role: str  # "user" | "assistant"
    text: str
    handled_by: str | None = None
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "role": self.role, "text": self.text, "handled_by": self.handled_by,
            "timestamp": self.timestamp,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ChatMessage":
        return cls(
            role=data["role"], text=data["text"], handled_by=data.get("handled_by"),
            timestamp=float(data.get("timestamp", time.time())),
        )


@dataclass
class ChatSession:
    session_id: str
    name: str
    messages: list[ChatMessage] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id, "name": self.name,
            "messages": [m.to_dict() for m in self.messages], "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ChatSession":
        return cls(
            session_id=data["session_id"], name=data["name"],
            messages=[ChatMessage.from_dict(m) for m in data.get("messages", [])],
            created_at=float(data.get("created_at", time.time())),
        )


class ChatSessionManager:
    """Owns N independently-named chat transcripts, all routed through
    the same `ConversationLoop` (§22.2) — this class never re-implements
    routing/model-calling logic, only which transcript a turn's messages
    are appended to (§29's "pure UX over what already exists" scope,
    same shape Phase 27's `ModelCompareTool` docstring already commits
    to). A turn is appended to the live in-memory session and persisted
    immediately, so a mid-conversation crash loses at most the one turn
    that was never durably recorded in the first place — same
    "never fail silently" posture (§0.2) applied to chat history instead
    of a tool call."""

    def __init__(self, *, path: str | Path, conversation: "ConversationLoop") -> None:
        self._path = Path(path)
        self._backup_path = Path(str(path) + ".bak")
        self._conversation = conversation
        self._sessions: dict[str, ChatSession] = {}
        self._load()

    def _load(self) -> None:
        data = _load_json_with_backup_fallback(
            self._path, self._backup_path, corrupted_error=ChatSessionStoreCorruptedError
        )
        self._sessions = {
            entry["session_id"]: ChatSession.from_dict(entry) for entry in data.get("sessions", [])
        }

    def _save(self) -> None:
        _atomic_write_json(
            self._path, self._backup_path,
            {"sessions": [s.to_dict() for s in self._sessions.values()]},
        )

    def create_session(self, name: str) -> ChatSession:
        import secrets as _secrets_module

        session = ChatSession(session_id=_secrets_module.token_hex(8), name=name)
        self._sessions[session.session_id] = session
        self._save()
        return session

    def get_session(self, session_id: str) -> ChatSession:
        try:
            return self._sessions[session_id]
        except KeyError:
            raise ChatSessionNotFoundError(session_id) from None

    def list_sessions(self) -> list[ChatSession]:
        return list(self._sessions.values())

    def delete_session(self, session_id: str) -> None:
        if session_id not in self._sessions:
            raise ChatSessionNotFoundError(session_id)
        del self._sessions[session_id]
        self._save()

    async def send(self, session_id: str, text: str) -> "TurnResult":
        """Routes `text` through the shared `ConversationLoop`, then
        appends both the user turn and the reply to `session_id`'s
        transcript. Raises `ChatSessionNotFoundError` for an unknown
        session rather than silently creating one (§0.2 - a typo'd
        session id must never look like a fresh, empty conversation)."""
        session = self.get_session(session_id)
        session.messages.append(ChatMessage(role="user", text=text))
        result = await self._conversation.handle_turn(text)
        session.messages.append(
            ChatMessage(role="assistant", text=result.reply_text, handled_by=result.handled_by)
        )
        self._save()
        return result
