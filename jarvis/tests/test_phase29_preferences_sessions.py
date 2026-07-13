"""
Phase 29 (Master Prompt §29) - Themes, sessions, presets (UX polish, low risk).
"""
from __future__ import annotations

from dataclasses import dataclass

import pytest

from jarvis.boot.conversation import ConversationLoop
from jarvis.ui.preferences import (
    ChatSessionManager,
    ChatSessionNotFoundError,
    ChatSessionStoreCorruptedError,
    InvalidThemeError,
    PresetNotFoundError,
    UIPreferencesStore,
    UIPreferencesStoreCorruptedError,
)


@dataclass
class _FakeModelResponse:
    text: str
    degraded: bool = False


class _FakeModelRouter:
    def __init__(self, reply: str = "a model reply"):
        self.reply = reply
        self.calls: list[str] = []

    async def route(self, prompt: str, **kwargs):
        self.calls.append(prompt)
        return _FakeModelResponse(text=self.reply)


def _conversation(reply: str = "a model reply") -> ConversationLoop:
    return ConversationLoop(model_router=_FakeModelRouter(reply=reply))


# ---------------------------------------------------------------------------
# Themes
# ---------------------------------------------------------------------------


def test_default_theme_is_system(tmp_path):
    store = UIPreferencesStore(path=tmp_path / "prefs.json")
    assert store.theme == "system"


def test_set_theme_persists_across_restart(tmp_path):
    """§29's Definition of Done: theme/preset state persists across
    restarts using the existing atomic-write pattern."""
    path = tmp_path / "prefs.json"
    store = UIPreferencesStore(path=path)
    store.set_theme("dark")

    reloaded = UIPreferencesStore(path=path)
    assert reloaded.theme == "dark"


def test_set_invalid_theme_raises_typed_error(tmp_path):
    store = UIPreferencesStore(path=tmp_path / "prefs.json")
    with pytest.raises(InvalidThemeError):
        store.set_theme("neon-pink")
    # Rejected theme never partially applies.
    assert store.theme == "system"


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------


def test_save_and_get_preset(tmp_path):
    store = UIPreferencesStore(path=tmp_path / "prefs.json")
    preset = store.save_preset("standup", prompt="Summarize my day", model="cloud-default")
    assert preset.name == "standup"
    fetched = store.get_preset("standup")
    assert fetched.prompt == "Summarize my day"
    assert fetched.model == "cloud-default"


def test_save_preset_with_existing_name_overwrites_in_place(tmp_path):
    store = UIPreferencesStore(path=tmp_path / "prefs.json")
    store.save_preset("standup", prompt="v1")
    store.save_preset("standup", prompt="v2")
    assert len(store.list_presets()) == 1
    assert store.get_preset("standup").prompt == "v2"


def test_get_and_delete_unknown_preset_raises_typed_error(tmp_path):
    store = UIPreferencesStore(path=tmp_path / "prefs.json")
    with pytest.raises(PresetNotFoundError):
        store.get_preset("nope")
    with pytest.raises(PresetNotFoundError):
        store.delete_preset("nope")


def test_delete_preset_removes_it(tmp_path):
    store = UIPreferencesStore(path=tmp_path / "prefs.json")
    store.save_preset("standup", prompt="Summarize my day")
    store.delete_preset("standup")
    assert store.list_presets() == []


def test_presets_and_theme_persist_together_across_restart(tmp_path):
    path = tmp_path / "prefs.json"
    store = UIPreferencesStore(path=path)
    store.set_theme("dark")
    store.save_preset("standup", prompt="Summarize my day", model="cloud-default")
    store.save_preset("brainstorm", prompt="Give me five ideas about X")

    reloaded = UIPreferencesStore(path=path)
    assert reloaded.theme == "dark"
    names = {p.name for p in reloaded.list_presets()}
    assert names == {"standup", "brainstorm"}
    assert reloaded.get_preset("standup").model == "cloud-default"


def test_preferences_store_recovers_from_corrupted_primary_via_backup(tmp_path):
    path = tmp_path / "prefs.json"
    store = UIPreferencesStore(path=path)
    store.set_theme("dark")  # save #1 -> backup does not exist yet
    store.save_preset("standup", prompt="v1")  # save #2 -> rotates save #1 to .bak

    path.write_text("{not valid json", encoding="utf-8")

    reloaded = UIPreferencesStore(path=path)
    # `.bak` holds the state as of save #1 (theme=dark, no presets yet) -
    # same one-write-behind semantics every other store in this codebase
    # already has.
    assert reloaded.theme == "dark"


def test_preferences_store_raises_when_both_copies_unreadable(tmp_path):
    path = tmp_path / "prefs.json"
    path.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(UIPreferencesStoreCorruptedError):
        UIPreferencesStore(path=path)


# ---------------------------------------------------------------------------
# Multi-session chat
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_session_and_send_appends_transcript(tmp_path):
    manager = ChatSessionManager(path=tmp_path / "sessions.json", conversation=_conversation("hi there"))
    session = manager.create_session("Trip planning")

    result = await manager.send(session.session_id, "Where should I go in April?")
    assert result.reply_text == "hi there"

    transcript = manager.get_session(session.session_id).messages
    assert [m.role for m in transcript] == ["user", "assistant"]
    assert transcript[0].text == "Where should I go in April?"
    assert transcript[1].text == "hi there"


@pytest.mark.asyncio
async def test_multiple_sessions_stay_independent(tmp_path):
    manager = ChatSessionManager(path=tmp_path / "sessions.json", conversation=_conversation("reply"))
    session_a = manager.create_session("Session A")
    session_b = manager.create_session("Session B")

    await manager.send(session_a.session_id, "hello from A")
    await manager.send(session_b.session_id, "hello from B")
    await manager.send(session_a.session_id, "second message in A")

    a_texts = [m.text for m in manager.get_session(session_a.session_id).messages]
    b_texts = [m.text for m in manager.get_session(session_b.session_id).messages]
    assert a_texts == ["hello from A", "reply", "second message in A", "reply"]
    assert b_texts == ["hello from B", "reply"]


@pytest.mark.asyncio
async def test_send_to_unknown_session_raises_typed_error(tmp_path):
    manager = ChatSessionManager(path=tmp_path / "sessions.json", conversation=_conversation())
    with pytest.raises(ChatSessionNotFoundError):
        await manager.send("does-not-exist", "hello?")


def test_delete_session_removes_it(tmp_path):
    manager = ChatSessionManager(path=tmp_path / "sessions.json", conversation=_conversation())
    session = manager.create_session("temp")
    manager.delete_session(session.session_id)
    assert manager.list_sessions() == []
    with pytest.raises(ChatSessionNotFoundError):
        manager.delete_session(session.session_id)


@pytest.mark.asyncio
async def test_chat_sessions_persist_across_restart(tmp_path):
    path = tmp_path / "sessions.json"
    manager = ChatSessionManager(path=path, conversation=_conversation("persisted reply"))
    session = manager.create_session("Trip planning")
    await manager.send(session.session_id, "Where should I go?")

    reloaded = ChatSessionManager(path=path, conversation=_conversation("new reply after restart"))
    reloaded_session = reloaded.get_session(session.session_id)
    assert reloaded_session.name == "Trip planning"
    assert [m.text for m in reloaded_session.messages] == ["Where should I go?", "persisted reply"]

    # And the restored session is still fully usable for new turns.
    result = await reloaded.send(session.session_id, "one more thing")
    assert result.reply_text == "new reply after restart"
    assert len(reloaded.get_session(session.session_id).messages) == 4


def test_chat_session_store_raises_when_both_copies_unreadable(tmp_path):
    path = tmp_path / "sessions.json"
    path.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ChatSessionStoreCorruptedError):
        ChatSessionManager(path=path, conversation=_conversation())
