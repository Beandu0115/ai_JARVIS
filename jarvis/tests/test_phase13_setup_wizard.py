"""
Phase 13 (Master Prompt §22.7) - `run_setup_wizard` tests. All terminal
I/O is faked (see the module's own docstring on why every I/O seam is
injectable) so this never needs a real TTY.
"""
from __future__ import annotations

import pytest

from jarvis.config.secrets import SecretsStore
from jarvis.config.setup_wizard import SecretPrompt, SetupIncompleteError, run_setup_wizard


@pytest.fixture()
def secrets(tmp_path):
    store = SecretsStore(secrets_file=tmp_path / "secrets.env")
    store._keyring = None  # type: ignore[attr-defined]
    store._backend = "file"  # type: ignore[attr-defined]
    return store


@pytest.mark.asyncio
async def test_entered_value_is_saved(secrets):
    prompts = [SecretPrompt(key="model_api_key", label="LLM key", required=False)]
    inputs = iter(["sk-test-123"])
    results = await run_setup_wizard(
        secrets=secrets,
        prompts=prompts,
        secret_input_fn=lambda _p: next(inputs),
        print_fn=lambda _s: None,
    )
    assert results == {"model_api_key": True}
    assert secrets.get("model_api_key") == "sk-test-123"


@pytest.mark.asyncio
async def test_blank_optional_value_is_skipped(secrets):
    prompts = [SecretPrompt(key="model_api_key", label="LLM key", required=False)]
    results = await run_setup_wizard(
        secrets=secrets,
        prompts=prompts,
        secret_input_fn=lambda _p: "",
        print_fn=lambda _s: None,
    )
    assert results == {"model_api_key": False}
    assert secrets.get("model_api_key") is None


@pytest.mark.asyncio
async def test_blank_required_value_raises(secrets):
    prompts = [SecretPrompt(key="model_api_key", label="LLM key", required=True)]
    with pytest.raises(SetupIncompleteError):
        await run_setup_wizard(
            secrets=secrets,
            prompts=prompts,
            secret_input_fn=lambda _p: "",
            print_fn=lambda _s: None,
        )


@pytest.mark.asyncio
async def test_already_configured_key_is_not_re_prompted(secrets):
    secrets.set("model_api_key", "existing-key")
    prompted = {"called": False}

    def _secret_input(_p):
        prompted["called"] = True
        return "should-not-be-used"

    prompts = [SecretPrompt(key="model_api_key", label="LLM key", required=False)]
    results = await run_setup_wizard(
        secrets=secrets, prompts=prompts, secret_input_fn=_secret_input, print_fn=lambda _s: None
    )
    assert results == {"model_api_key": True}
    assert not prompted["called"]
    assert secrets.get("model_api_key") == "existing-key"


@pytest.mark.asyncio
async def test_failed_validator_does_not_save_the_key(secrets):
    async def _always_fails(value: str):
        return False, "key rejected by provider"

    prompts = [
        SecretPrompt(key="model_api_key", label="LLM key", required=False, validator=_always_fails)
    ]
    results = await run_setup_wizard(
        secrets=secrets,
        prompts=prompts,
        secret_input_fn=lambda _p: "bad-key",
        print_fn=lambda _s: None,
    )
    assert results == {"model_api_key": False}
    assert secrets.get("model_api_key") is None


@pytest.mark.asyncio
async def test_passing_validator_saves_the_key(secrets):
    async def _always_passes(value: str):
        return True, "looks valid"

    prompts = [
        SecretPrompt(key="model_api_key", label="LLM key", required=False, validator=_always_passes)
    ]
    results = await run_setup_wizard(
        secrets=secrets,
        prompts=prompts,
        secret_input_fn=lambda _p: "good-key",
        print_fn=lambda _s: None,
    )
    assert results == {"model_api_key": True}
    assert secrets.get("model_api_key") == "good-key"


@pytest.mark.asyncio
async def test_no_keys_configured_prints_offline_mode_notice(secrets):
    prompts = [SecretPrompt(key="model_api_key", label="LLM key", required=False)]
    printed = []
    await run_setup_wizard(
        secrets=secrets, prompts=prompts, secret_input_fn=lambda _p: "", print_fn=printed.append
    )
    assert any("offline" in line.lower() or "local" in line.lower() for line in printed)
