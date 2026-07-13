"""
Phase 13 (Master Prompt §22.5-.6) - `SecretsStore` and `validate_config` tests.
"""
from __future__ import annotations


import pytest

from jarvis.config.secrets import SecretsStore
from jarvis.config.settings import Config
from jarvis.config.validation import ConfigValidationError, validate_config


# ---------------------------------------------------------------------------
# SecretsStore (file backend — no real keyring in CI)
# ---------------------------------------------------------------------------

@pytest.fixture()
def secrets(tmp_path, monkeypatch):
    # Force the file fallback deterministically, regardless of whether a
    # real keyring backend happens to be importable in this environment.
    store = SecretsStore(secrets_file=tmp_path / "secrets.env")
    store._keyring = None  # type: ignore[attr-defined]
    store._backend = "file"  # type: ignore[attr-defined]
    return store


def test_set_then_get_roundtrips(secrets):
    secrets.set("model_api_key", "sk-abc123")
    assert secrets.get("model_api_key") == "sk-abc123"


def test_get_missing_key_returns_none(secrets):
    assert secrets.get("never_set") is None


def test_env_var_takes_precedence_over_stored_value(secrets, monkeypatch):
    secrets.set("model_api_key", "stored-value")
    monkeypatch.setenv("JARVIS_MODEL_API_KEY", "env-value")
    assert secrets.get("model_api_key") == "env-value"


def test_delete_removes_key(secrets):
    secrets.set("temp_key", "value")
    secrets.delete("temp_key")
    assert secrets.get("temp_key") is None


def test_secrets_file_is_permission_restricted(secrets):
    secrets.set("k", "v")
    mode = secrets._secrets_file.stat().st_mode & 0o777  # type: ignore[attr-defined]
    assert mode == 0o600


def test_multiple_secrets_all_persist(secrets):
    secrets.set("a", "1")
    secrets.set("b", "2")
    assert secrets.get("a") == "1"
    assert secrets.get("b") == "2"


# ---------------------------------------------------------------------------
# validate_config
# ---------------------------------------------------------------------------

def _config(**overrides) -> Config:
    data = {"logging": {"level": "INFO"}, "mcp": {"gateway_port": 8765}}
    data.update(overrides)
    return Config(data)


def test_valid_config_passes(tmp_path):
    secrets = SecretsStore(secrets_file=tmp_path / "s.env")
    secrets._keyring = None  # type: ignore[attr-defined]
    validate_config(_config(), secrets)  # should not raise


def test_invalid_log_level_is_reported(tmp_path):
    secrets = SecretsStore(secrets_file=tmp_path / "s.env")
    secrets._keyring = None  # type: ignore[attr-defined]
    cfg = _config(logging={"level": "SUPER_VERBOSE"})
    with pytest.raises(ConfigValidationError) as exc_info:
        validate_config(cfg, secrets)
    assert any("logging.level" in p for p in exc_info.value.problems)


def test_invalid_port_is_reported(tmp_path):
    secrets = SecretsStore(secrets_file=tmp_path / "s.env")
    secrets._keyring = None  # type: ignore[attr-defined]
    cfg = _config(mcp={"gateway_port": 999999})
    with pytest.raises(ConfigValidationError) as exc_info:
        validate_config(cfg, secrets)
    assert any("mcp.gateway_port" in p for p in exc_info.value.problems)


def test_all_problems_reported_at_once_not_just_first(tmp_path):
    secrets = SecretsStore(secrets_file=tmp_path / "s.env")
    secrets._keyring = None  # type: ignore[attr-defined]
    cfg = _config(logging={"level": "BAD"}, mcp={"gateway_port": -1})
    with pytest.raises(ConfigValidationError) as exc_info:
        validate_config(cfg, secrets)
    assert len(exc_info.value.problems) >= 2


def test_non_localhost_ui_host_without_auth_token_is_reported(tmp_path):
    secrets = SecretsStore(secrets_file=tmp_path / "s.env")
    secrets._keyring = None  # type: ignore[attr-defined]
    cfg = _config(ui={"host": "0.0.0.0", "auth_token_set": False})
    with pytest.raises(ConfigValidationError) as exc_info:
        validate_config(cfg, secrets)
    assert any("ui.host" in p for p in exc_info.value.problems)
