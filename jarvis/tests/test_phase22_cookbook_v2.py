"""
Phase 22 (Master Prompt §25): Cookbook v2 - quant-format-aware fit scoring
+ remote server serving.

Definition of Done, both halves:
  (a) fit-score output includes the quant format actually being scored,
      verified by a test asserting two identically-sized models in
      different formats get different scores.
  (b) remote serving is fully inert (no SSH connection attempted) unless
      both admin-gated per Phase 20 and explicitly enabled per host.
"""
from __future__ import annotations

from dataclasses import dataclass

import pytest

from jarvis.models.cookbook import (
    FitScore,
    HardwareInfo,
    InstalledModel,
    compute_fit_score,
    detect_quant_format,
)
from jarvis.models.remote_serving import (
    RemoteHostConfig,
    RemoteModelServingGateway,
    RemoteServingConnectionError,
    RemoteServingCredentialError,
    RemoteServingNotEnabledError,
    SSHCommandResult,
)
from jarvis.security.permission_broker import (
    AdminPrivilegeRequiredError,
    PermissionBroker,
    Scope,
)


@dataclass
class _FakeUser:
    user_id: str
    is_admin: bool


class _RecordingSSHTransport:
    """Fake SSH transport - if `run` is ever called, a connection was
    attempted. Tests assert on `self.calls` to prove the inert-by-default
    gates actually short-circuit before any transport call."""

    def __init__(self, result: SSHCommandResult | None = None, raise_exc: Exception | None = None):
        self._result = result or SSHCommandResult(exit_code=0, stdout="ok", stderr="")
        self._raise_exc = raise_exc
        self.calls = 0

    def run(self, *, host, port, username, key_path, command, timeout_s):
        self.calls += 1
        if self._raise_exc:
            raise self._raise_exc
        return self._result


class _FakeSecretsStore:
    """Minimal in-memory stand-in for `SecretsStore` - avoids touching the
    real keyring/file backend in tests."""

    def __init__(self):
        self._data: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self._data.get(name)

    def set(self, name: str, value: str) -> None:
        self._data[name] = value


# ---------------------------------------------------------------------------
# (a) Quant-format-aware fit scoring
# ---------------------------------------------------------------------------


def test_detect_quant_format_from_ollama_details_quantization_level():
    assert detect_quant_format("llama3:8b", {"format": "gguf", "quantization_level": "Q4_K_M"}) == "gguf-q4"
    assert detect_quant_format("llama3:8b", {"format": "gguf", "quantization_level": "Q8_0"}) == "gguf-q8"


def test_detect_quant_format_from_gguf_with_unparseable_level_defaults_sanely():
    assert detect_quant_format("mystery-model", {"format": "gguf", "quantization_level": ""}) == "gguf-q4"


def test_detect_quant_format_from_safetensors_details_is_fp16():
    assert detect_quant_format("mystery-model", {"format": "safetensors"}) == "fp16"


def test_detect_quant_format_falls_back_to_name_tokens_with_no_details():
    assert detect_quant_format("llama3-8b-q4") == "gguf-q4"
    assert detect_quant_format("llama3-8b-awq") == "awq"
    assert detect_quant_format("llama3-8b-fp16") == "fp16"


def test_detect_quant_format_unknown_when_nothing_matches():
    assert detect_quant_format("mystery-model") == "unknown"


def test_two_identically_sized_models_in_different_formats_get_different_scores():
    """The Phase 22 Definition of Done's exact headline assertion."""
    hardware = HardwareInfo(cpu_count=8, total_ram_gb=16.0)
    same_size = 8_000_000_000

    fp16_model = InstalledModel(name="model-a", size_bytes=same_size, quant_format="fp16")
    q4_model = InstalledModel(name="model-b", size_bytes=same_size, quant_format="gguf-q4")

    fp16_score = compute_fit_score(fp16_model, hardware)
    q4_score = compute_fit_score(q4_model, hardware)

    assert fp16_score.quant_format == "fp16"
    assert q4_score.quant_format == "gguf-q4"
    assert fp16_score.estimated_runtime_gb != q4_score.estimated_runtime_gb
    assert fp16_score.score != q4_score.score
    # Heavier quantization (Q4) needs less runtime memory than fp16 for the
    # same on-disk size, so it should score at least as well.
    assert q4_score.score >= fp16_score.score


def test_fit_score_fits_true_when_hardware_has_enough_headroom():
    hardware = HardwareInfo(cpu_count=8, total_ram_gb=64.0)
    model = InstalledModel(name="small", size_bytes=2_000_000_000, quant_format="gguf-q4")
    score = compute_fit_score(model, hardware)
    assert isinstance(score, FitScore)
    assert score.fits is True


def test_fit_score_fits_false_when_hardware_is_too_small():
    hardware = HardwareInfo(cpu_count=4, total_ram_gb=2.0)
    model = InstalledModel(name="huge", size_bytes=140_000_000_000, quant_format="fp32")
    score = compute_fit_score(model, hardware)
    assert score.fits is False


def test_fit_score_with_unknown_size_is_zero_not_an_error():
    hardware = HardwareInfo(cpu_count=8, total_ram_gb=16.0)
    model = InstalledModel(name="no-size-info")
    score = compute_fit_score(model, hardware)
    assert score.estimated_runtime_gb == 0.0
    assert score.score == 0.0
    assert score.fits is False


# ---------------------------------------------------------------------------
# (b) Remote server serving - admin-gated, inert-by-default
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_non_admin_user_is_denied_before_any_ssh_connection():
    broker = PermissionBroker()
    broker.grant("agent.system", Scope("remote_model_serving", "serve", "gpu-box"))
    secrets = _FakeSecretsStore()
    transport = _RecordingSSHTransport()
    gateway = RemoteModelServingGateway(broker, secrets, transport=transport)
    gateway.set_ssh_key_path("gpu-box", "/home/user/.ssh/id_ed25519")

    host = RemoteHostConfig(host="gpu-box", username="jarvis", enabled=True)
    user = _FakeUser(user_id="u-1", is_admin=False)

    with pytest.raises(AdminPrivilegeRequiredError):
        await gateway.serve_model(user=user, agent_id="agent.system", host_config=host, model_name="llama3:8b")

    assert transport.calls == 0  # never even attempted a connection


@pytest.mark.asyncio
async def test_admin_but_host_not_enabled_is_denied_before_any_ssh_connection():
    """Both gates must be open - admin alone is not enough (§0.9)."""
    broker = PermissionBroker()
    broker.grant("agent.system", Scope("remote_model_serving", "serve", "gpu-box"))
    secrets = _FakeSecretsStore()
    transport = _RecordingSSHTransport()
    gateway = RemoteModelServingGateway(broker, secrets, transport=transport)
    gateway.set_ssh_key_path("gpu-box", "/home/user/.ssh/id_ed25519")

    host = RemoteHostConfig(host="gpu-box", username="jarvis", enabled=False)
    admin = _FakeUser(user_id="admin-1", is_admin=True)

    with pytest.raises(RemoteServingNotEnabledError):
        await gateway.serve_model(user=admin, agent_id="agent.system", host_config=host, model_name="llama3:8b")

    assert transport.calls == 0  # still never attempted a connection


@pytest.mark.asyncio
async def test_admin_and_enabled_but_no_ssh_key_configured_raises_typed_error():
    broker = PermissionBroker()
    broker.grant("agent.system", Scope("remote_model_serving", "serve", "gpu-box"))
    secrets = _FakeSecretsStore()
    transport = _RecordingSSHTransport()
    gateway = RemoteModelServingGateway(broker, secrets, transport=transport)

    host = RemoteHostConfig(host="gpu-box", username="jarvis", enabled=True)
    admin = _FakeUser(user_id="admin-1", is_admin=True)

    with pytest.raises(RemoteServingCredentialError):
        await gateway.serve_model(user=admin, agent_id="agent.system", host_config=host, model_name="llama3:8b")

    assert transport.calls == 0


@pytest.mark.asyncio
async def test_admin_and_enabled_and_key_configured_actually_connects():
    broker = PermissionBroker()
    broker.grant("agent.system", Scope("remote_model_serving", "serve", "gpu-box"))
    secrets = _FakeSecretsStore()
    transport = _RecordingSSHTransport(result=SSHCommandResult(exit_code=0, stdout="running", stderr=""))
    gateway = RemoteModelServingGateway(broker, secrets, transport=transport)
    gateway.set_ssh_key_path("gpu-box", "/home/user/.ssh/id_ed25519")

    host = RemoteHostConfig(host="gpu-box", username="jarvis", enabled=True)
    admin = _FakeUser(user_id="admin-1", is_admin=True)

    result = await gateway.serve_model(
        user=admin, agent_id="agent.system", host_config=host, model_name="llama3:8b"
    )

    assert transport.calls == 1
    assert result.exit_code == 0


@pytest.mark.asyncio
async def test_ssh_command_non_zero_exit_raises_typed_error_not_silent():
    broker = PermissionBroker()
    broker.grant("agent.system", Scope("remote_model_serving", "serve", "gpu-box"))
    secrets = _FakeSecretsStore()
    transport = _RecordingSSHTransport(
        result=SSHCommandResult(exit_code=1, stdout="", stderr="ollama: command not found")
    )
    gateway = RemoteModelServingGateway(broker, secrets, transport=transport)
    gateway.set_ssh_key_path("gpu-box", "/home/user/.ssh/id_ed25519")

    host = RemoteHostConfig(host="gpu-box", username="jarvis", enabled=True)
    admin = _FakeUser(user_id="admin-1", is_admin=True)

    with pytest.raises(RemoteServingConnectionError):
        await gateway.serve_model(user=admin, agent_id="agent.system", host_config=host, model_name="llama3:8b")


@pytest.mark.asyncio
async def test_ssh_network_failure_raises_typed_error_not_silent():
    broker = PermissionBroker()
    broker.grant("agent.system", Scope("remote_model_serving", "serve", "gpu-box"))
    secrets = _FakeSecretsStore()
    transport = _RecordingSSHTransport(raise_exc=RemoteServingConnectionError("host unreachable"))
    gateway = RemoteModelServingGateway(broker, secrets, transport=transport)
    gateway.set_ssh_key_path("gpu-box", "/home/user/.ssh/id_ed25519")

    host = RemoteHostConfig(host="gpu-box", username="jarvis", enabled=True)
    admin = _FakeUser(user_id="admin-1", is_admin=True)

    with pytest.raises(RemoteServingConnectionError):
        await gateway.serve_model(user=admin, agent_id="agent.system", host_config=host, model_name="llama3:8b")


def test_remote_model_serving_domain_is_admin_gated():
    from jarvis.security.permission_broker import ADMIN_ONLY_DOMAINS

    assert RemoteModelServingGateway.domain in ADMIN_ONLY_DOMAINS


@pytest.mark.asyncio
async def test_admin_scope_not_granted_to_agent_still_denied_after_admin_check():
    """Admin privilege satisfies gate 1 but the underlying per-agent scope
    grant (§10.1) is still required - Phase 20's admin flag augments the
    existing scope check, it doesn't bypass it."""
    broker = PermissionBroker()  # no grant for agent.system at all
    secrets = _FakeSecretsStore()
    transport = _RecordingSSHTransport()
    gateway = RemoteModelServingGateway(broker, secrets, transport=transport)
    gateway.set_ssh_key_path("gpu-box", "/home/user/.ssh/id_ed25519")

    host = RemoteHostConfig(host="gpu-box", username="jarvis", enabled=True)
    admin = _FakeUser(user_id="admin-1", is_admin=True)

    from jarvis.security.permission_broker import PermissionDenied

    with pytest.raises(PermissionDenied):
        await gateway.serve_model(user=admin, agent_id="agent.system", host_config=host, model_name="llama3:8b")

    assert transport.calls == 0
