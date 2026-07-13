"""
Phase 20 (Master Prompt §25): UserStore — accounts, admin flag, and
stdlib-only TOTP 2FA.

Covers the Definition of Done's explicit bar: TOTP enrollment/verification
has a passing test including the wrong-code-rejected and
code-reuse-rejected cases, plus corruption-safe persistence (§0.2) and
the zero-config "no users.json means empty store, not an error" default.
"""
from __future__ import annotations

import json
import time

import pytest

from jarvis.security.users import (
    InvalidCredentialsError,
    InvalidTOTPCodeError,
    TOTPRequiredError,
    UserAlreadyExistsError,
    UserNotFoundError,
    UserStore,
    UsersStoreCorruptedError,
    current_totp_code,
)


def _store(tmp_path) -> UserStore:
    return UserStore(path=tmp_path / "users.json")


# -- zero-config default ----------------------------------------------------


def test_missing_file_is_an_empty_store_not_an_error(tmp_path):
    store = _store(tmp_path)
    assert store.list_users() == []


# -- CRUD --------------------------------------------------------------------


def test_create_and_fetch_user(tmp_path):
    store = _store(tmp_path)
    user = store.create_user("alice", "correct horse battery staple", is_admin=True)
    assert user.is_admin is True
    fetched = store.get_by_username("alice")
    assert fetched.user_id == user.user_id


def test_create_duplicate_username_raises(tmp_path):
    store = _store(tmp_path)
    store.create_user("alice", "pw12345678")
    with pytest.raises(UserAlreadyExistsError):
        store.create_user("alice", "different-password")


def test_get_unknown_user_raises_typed_error(tmp_path):
    store = _store(tmp_path)
    with pytest.raises(UserNotFoundError):
        store.get_by_username("nobody")
    with pytest.raises(UserNotFoundError):
        store.get_user("not-a-real-id")


def test_password_hash_is_never_stored_in_plaintext(tmp_path):
    store = _store(tmp_path)
    store.create_user("alice", "correct horse battery staple")
    raw = json.loads((tmp_path / "users.json").read_text())
    assert "correct horse battery staple" not in json.dumps(raw)


# -- login: password only ----------------------------------------------------


def test_authenticate_correct_password(tmp_path):
    store = _store(tmp_path)
    store.create_user("alice", "s3cret-pw")
    user = store.authenticate("alice", "s3cret-pw")
    assert user.username == "alice"


def test_authenticate_wrong_password_raises(tmp_path):
    store = _store(tmp_path)
    store.create_user("alice", "s3cret-pw")
    with pytest.raises(InvalidCredentialsError):
        store.authenticate("alice", "wrong-password")


def test_authenticate_unknown_username_raises_same_error_as_wrong_password(tmp_path):
    store = _store(tmp_path)
    store.create_user("alice", "s3cret-pw")
    with pytest.raises(InvalidCredentialsError):
        store.authenticate("nobody-registered", "whatever")


# -- persistence survives a reload --------------------------------------------


def test_users_persist_across_store_instances(tmp_path):
    path = tmp_path / "users.json"
    UserStore(path=path).create_user("alice", "s3cret-pw", is_admin=True)
    reloaded = UserStore(path=path)
    user = reloaded.get_by_username("alice")
    assert user.is_admin is True
    assert reloaded.authenticate("alice", "s3cret-pw").username == "alice"


def test_corrupted_primary_and_backup_raises_typed_error(tmp_path):
    path = tmp_path / "users.json"
    path.write_text("{ not valid json", encoding="utf-8")
    (tmp_path / "users.json.bak").write_text("also not valid json", encoding="utf-8")
    with pytest.raises(UsersStoreCorruptedError):
        UserStore(path=path)


def test_corrupted_primary_recovers_from_valid_backup(tmp_path):
    path = tmp_path / "users.json"
    good_store = UserStore(path=path)
    user = good_store.create_user("alice", "s3cret-pw")
    # `.bak` is only written when the primary already exists at save time
    # (rotate-before-overwrite), so a second save is needed to produce one.
    good_store.set_admin(user.user_id, True)
    # Simulate a crash mid-write on the primary: `.bak` (the state just
    # before that last save) is still a fully valid, recoverable file.
    path.write_text("{ corrupted", encoding="utf-8")
    recovered = UserStore(path=path)
    assert recovered.get_by_username("alice").username == "alice"


# -- TOTP enrollment ------------------------------------------------------


def test_totp_not_enabled_until_enrollment_is_confirmed(tmp_path):
    store = _store(tmp_path)
    user = store.create_user("alice", "s3cret-pw")
    secret = store.enroll_totp(user.user_id)
    assert store.get_user(user.user_id).totp_enabled is False
    code = current_totp_code(secret)
    store.confirm_totp_enrollment(user.user_id, code)
    assert store.get_user(user.user_id).totp_enabled is True


def test_confirm_enrollment_with_wrong_code_is_rejected(tmp_path):
    store = _store(tmp_path)
    user = store.create_user("alice", "s3cret-pw")
    store.enroll_totp(user.user_id)
    with pytest.raises(InvalidTOTPCodeError):
        store.confirm_totp_enrollment(user.user_id, "000000")
    assert store.get_user(user.user_id).totp_enabled is False


# -- login with 2FA enabled --------------------------------------------------


def _enroll_and_enable(store: UserStore, user_id: str) -> str:
    secret = store.enroll_totp(user_id)
    store.confirm_totp_enrollment(user_id, current_totp_code(secret))
    return secret


def test_login_without_code_raises_totp_required(tmp_path):
    store = _store(tmp_path)
    user = store.create_user("alice", "s3cret-pw")
    _enroll_and_enable(store, user.user_id)
    with pytest.raises(TOTPRequiredError):
        store.authenticate("alice", "s3cret-pw")


def test_login_with_correct_code_succeeds(tmp_path):
    store = _store(tmp_path)
    user = store.create_user("alice", "s3cret-pw")
    secret = _enroll_and_enable(store, user.user_id)
    # Enrollment already consumed *this* 30s step's code (replay guard) —
    # a real authenticator app would show the *next* step's code by the
    # time a person finishes typing their password, so simulate that.
    next_step_code = current_totp_code(secret, at=time.time() + 30)
    logged_in = store.authenticate("alice", "s3cret-pw", totp_code=next_step_code)
    assert logged_in.username == "alice"


def test_login_with_wrong_code_is_rejected(tmp_path):
    store = _store(tmp_path)
    user = store.create_user("alice", "s3cret-pw")
    _enroll_and_enable(store, user.user_id)
    with pytest.raises(InvalidTOTPCodeError):
        store.authenticate("alice", "s3cret-pw", totp_code="000000")


def test_totp_code_cannot_be_reused_replay_protection(tmp_path):
    store = _store(tmp_path)
    user = store.create_user("alice", "s3cret-pw")
    secret = _enroll_and_enable(store, user.user_id)
    # enrollment already consumed this step's code — use the next step's
    # code for the first login so it's actually fresh
    code = current_totp_code(secret, at=time.time() + 30)
    # first use succeeds
    store.authenticate("alice", "s3cret-pw", totp_code=code)
    # replaying the exact same code must be rejected, even though it's
    # still numerically "current" within the same 30s step
    with pytest.raises(InvalidTOTPCodeError):
        store.authenticate("alice", "s3cret-pw", totp_code=code)


def test_disable_totp_removes_the_requirement(tmp_path):
    store = _store(tmp_path)
    user = store.create_user("alice", "s3cret-pw")
    _enroll_and_enable(store, user.user_id)
    store.disable_totp(user.user_id)
    # no code needed anymore
    assert store.authenticate("alice", "s3cret-pw").username == "alice"
