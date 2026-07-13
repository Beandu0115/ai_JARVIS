"""
Phase 20 (Master Prompt §25): SessionManager — in-memory dashboard login
sessions issued after a successful `UserStore.authenticate()`.
"""
from __future__ import annotations

import time

import pytest

from jarvis.security.sessions import SessionManager, SessionNotFoundError


def test_create_and_resolve_session():
    sessions = SessionManager()
    token = sessions.create("user-1")
    assert sessions.resolve(token) == "user-1"


def test_unknown_token_raises_typed_error():
    sessions = SessionManager()
    with pytest.raises(SessionNotFoundError):
        sessions.resolve("not-a-real-token")


def test_revoked_token_is_rejected_on_the_next_call():
    sessions = SessionManager()
    token = sessions.create("user-1")
    sessions.revoke(token)
    with pytest.raises(SessionNotFoundError):
        sessions.resolve(token)


def test_expired_session_is_rejected():
    sessions = SessionManager(ttl_seconds=0.01)
    token = sessions.create("user-1")
    time.sleep(0.05)
    with pytest.raises(SessionNotFoundError):
        sessions.resolve(token)


def test_revoke_all_for_user_clears_every_session_for_that_user_only():
    sessions = SessionManager()
    token_a1 = sessions.create("user-a")
    token_a2 = sessions.create("user-a")
    token_b = sessions.create("user-b")
    sessions.revoke_all_for_user("user-a")
    with pytest.raises(SessionNotFoundError):
        sessions.resolve(token_a1)
    with pytest.raises(SessionNotFoundError):
        sessions.resolve(token_a2)
    assert sessions.resolve(token_b) == "user-b"
