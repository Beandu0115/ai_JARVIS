"""
Remote server serving (Master Prompt §25, Phase 22 half b).

An opt-in path for running a recommended model (from `cookbook.py`,
Phase 15/22) on a separate machine over SSH, instead of locally via
Ollama. Two gates, both must be open before any SSH connection is even
attempted (§0.9's "don't build infrastructure before the trigger is
real"):

  1. Admin privilege - enforced through `PermissionBroker.enforce_for_user`
     (Phase 20, §25), reusing that as the single enforcement point (§0.12)
     rather than a second authorization layer. `"remote_model_serving"` is
     in `ADMIN_ONLY_DOMAINS`.
  2. Explicit per-host opt-in - `RemoteHostConfig.enabled` defaults to
     `False`. A host with no config, or `enabled=False`, is fully inert:
     `serve_model` raises `RemoteServingNotEnabledError` before touching
     the network, same as every other "explicitly enabled" gate in this
     codebase (§4.2's local/cloud switches, Phase 20's `multi_user_enabled`).

No new dependency for the transport: the system's own `ssh` client via
`subprocess`, same "real command-line tool, no new library" choice as
`cookbook.py`'s `nvidia-smi` probe (§0.9) - not `paramiko`. An injectable
`SSHTransport` seam (same shape as every `HttpTransport` in this codebase)
lets tests exercise every failure mode without a real SSH connection.

The SSH private-key *path* (never the key material itself) is stored in
`SecretsStore` (§22.5), keyed per host - reusing the exact same
credential-storage module every other integration in this codebase already
uses, per §25 Phase 22's own "no new persistence technology" instruction.
"""
from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from typing import Protocol

from jarvis.config.secrets import SecretsStore
from jarvis.security.permission_broker import PermissionBroker, Scope

logger = logging.getLogger("jarvis.models.remote_serving")


class RemoteServingError(Exception):
    """Base for all remote-serving failures."""


class RemoteServingNotEnabledError(RemoteServingError):
    """Raised when a host isn't explicitly opted in. No SSH connection is
    ever attempted in this case - this exception is raised *before* the
    transport is invoked at all."""


class RemoteServingCredentialError(RemoteServingError):
    """No SSH key path configured for the requested host."""


class RemoteServingConnectionError(RemoteServingError):
    """The SSH command itself failed - unreachable host, rejected auth,
    non-zero remote exit code, or a local `ssh` invocation failure. Always
    a typed error, never a silent no-op (§0.2)."""


@dataclass
class RemoteHostConfig:
    """Per-host remote-serving configuration. `enabled` defaults to
    `False` - a host must be explicitly opted into before Phase 22's
    remote-serving path will ever contact it."""

    host: str
    username: str
    port: int = 22
    enabled: bool = False


@dataclass
class SSHCommandResult:
    exit_code: int
    stdout: str
    stderr: str


class SSHTransport(Protocol):
    """Injectable seam over the system `ssh` client, so tests can force
    every failure mode (unreachable host, auth rejected, non-zero exit)
    without a real network call - same shape as every `HttpTransport` in
    this codebase (§0.3)."""

    def run(
        self, *, host: str, port: int, username: str, key_path: str, command: str, timeout_s: float
    ) -> SSHCommandResult: ...


class SubprocessSSHTransport:
    """Real transport used in production: shells out to the system `ssh`
    binary in batch mode (never prompts, never falls back to a password)
    with the configured private key."""

    def run(
        self, *, host: str, port: int, username: str, key_path: str, command: str, timeout_s: float = 30.0
    ) -> SSHCommandResult:
        try:
            proc = subprocess.run(
                [
                    "ssh",
                    "-i", key_path,
                    "-p", str(port),
                    "-o", "BatchMode=yes",
                    "-o", "StrictHostKeyChecking=accept-new",
                    "-o", f"ConnectTimeout={int(timeout_s)}",
                    f"{username}@{host}",
                    command,
                ],
                capture_output=True,
                text=True,
                timeout=timeout_s,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RemoteServingConnectionError(f"ssh invocation to '{host}' failed: {exc}") from exc

        return SSHCommandResult(exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


class RemoteModelServingGateway:
    """The one entrypoint for Phase 22's remote-serving path. Every call
    goes through the admin gate and the per-host opt-in gate, in that
    order, before any SSH connection is attempted."""

    domain = "remote_model_serving"

    def __init__(
        self,
        permission_broker: PermissionBroker,
        secrets: SecretsStore,
        transport: SSHTransport | None = None,
    ) -> None:
        self._broker = permission_broker
        self._secrets = secrets
        self._transport = transport or SubprocessSSHTransport()

    @staticmethod
    def _key_secret_name(host: str) -> str:
        return f"remote_ssh_key_{host.replace('.', '_').replace(':', '_')}"

    def set_ssh_key_path(self, host: str, key_path: str) -> None:
        """Stores the SSH private-key *path* (not the key material) via
        `SecretsStore`, keyed per host - same credential-storage pattern
        every other integration in this codebase already uses."""
        self._secrets.set(self._key_secret_name(host), key_path)
        logger.info("remote serving ssh key path configured host=%s", host)

    async def serve_model(
        self,
        *,
        user: object,
        agent_id: str,
        host_config: RemoteHostConfig,
        model_name: str,
    ) -> SSHCommandResult:
        """Runs `ollama run <model_name>` on the configured remote host.
        Raises before any network activity if either gate is closed."""
        # Gate 1: admin privilege, enforced through PermissionBroker - the
        # same single enforcement point as every other admin-only domain
        # from Phase 20 (§0.12).
        self._broker.enforce_for_user(
            user=user,  # type: ignore[arg-type]
            agent_id=agent_id,
            requested=Scope(self.domain, "serve", host_config.host),
        )

        # Gate 2: explicit per-host opt-in - inert unless True (§0.9).
        if not host_config.enabled:
            raise RemoteServingNotEnabledError(
                f"remote serving is not enabled for host '{host_config.host}' - "
                "set RemoteHostConfig.enabled=True to opt in explicitly before "
                "any SSH connection is attempted"
            )

        key_path = self._secrets.get(self._key_secret_name(host_config.host))
        if not key_path:
            raise RemoteServingCredentialError(
                f"no SSH key configured for host '{host_config.host}' - "
                "call set_ssh_key_path() before serve_model()"
            )

        command = f"ollama run {model_name} --keepalive 24h"
        result = self._transport.run(
            host=host_config.host,
            port=host_config.port,
            username=host_config.username,
            key_path=key_path,
            command=command,
            timeout_s=30.0,
        )
        if result.exit_code != 0:
            raise RemoteServingConnectionError(
                f"remote command failed on '{host_config.host}' "
                f"(exit {result.exit_code}): {result.stderr[:200]}"
            )

        logger.info(
            "remote model serving invoked host=%s model=%s agent=%s", host_config.host, model_name, agent_id
        )
        return result
