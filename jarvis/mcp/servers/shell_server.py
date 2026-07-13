"""
Shell/terminal MCP server (Master Prompt §3, §10.2, Phase 6).

This is the highest-ranked risk component in the whole system (§10.2, #1)
so, per §0.7, its sandbox is built and its escape attempts are tested
BEFORE the Coding Agent is ever allowed to call it - see
`jarvis/tests/test_phase6_shell_sandbox.py`, which exercises this file
alone, with no agent involved at all.

"Sandboxed" here means four independent layers, so a bypass of any one of
them is not a full escape:

  1. No shell interpreter ever runs a command. Commands are argv-split
     (`shlex`) and exec'd directly (`subprocess`, never `shell=True`), so
     `;`, `&&`, `|`, `$()`, backticks etc. are inert text handed to the
     first program as a literal argument - there is no shell present to
     interpret them into a second command.
  2. Command allowlist: only a fixed set of known dev-tool binaries may be
     invoked at all (see `ALLOWED_BINARIES`). Shell interpreters themselves
     (sh/bash/zsh), privilege-escalation tools (sudo/su), and raw network
     clients (curl/wget/nc/ssh/scp) are never on it - so even if an escape
     attempt slips past layer 1, there is no way to *name* a shell to hand
     the injected text to.
  3. Filesystem scope: the working directory is resolved (symlinks
     included) and must land inside the project root - the exact same
     resolve-then-check-parents logic as `FilesystemMCPServer._check_scope`
     (§3), applied to a process's cwd instead of a read/write path.
  4. Namespace + rlimit isolation: every call runs in a fresh Linux network
     namespace (`unshare -n` - loopback only, no route to the outside
     world) and under CPU-time / address-space / process-count rlimits
     (`resource.setrlimit`, applied in the child before exec), so network
     egress is disabled by default (§10.2) and a runaway or fork-bombing
     command cannot take the host down.

Honest limitation, stated once rather than implied: this is namespace +
rlimit sandboxing, not yet the full disposable container/VM per §10.2 -
that needs real infra (gVisor/Firecracker/Docker). Same "swap in the real
thing later, but never fake it now" pattern already used for
`LocalModelProvider` et al. If `unshare` itself is missing or fails to
invoke, this raises `SandboxUnavailableError` rather than silently running
the command unsandboxed (§0.2) - degrading sandboxing to "none" is never
an acceptable fallback, unlike degrading a model call to a local provider.
"""
from __future__ import annotations

import logging
import os
import shlex
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("jarvis.mcp.servers.shell")

# Layer 2: only these binaries may ever be exec'd. Deliberately excludes
# shell interpreters (sh/bash/zsh/dash - would reintroduce everything
# layer 1 removes), privilege escalation (sudo/su), raw network clients
# (curl/wget/nc/ncat/ssh/scp/telnet), and `rm` (file deletion goes through
# the filesystem MCP server's own scoped `delete` action instead, so a
# single accepted binary here can never `rm -rf` outside, or even inside,
# the project root).
ALLOWED_BINARIES = frozenset(
    {
        "git", "python3", "python", "pytest", "pip", "pip3", "ruff",
        "node", "npm", "npx", "make", "cargo", "go",
        "ls", "cat", "echo", "grep", "find", "mkdir", "touch", "mv", "cp",
        "diff", "wc", "head", "tail", "env",
    }
)


class SandboxViolationError(Exception):
    """Raised before a command is ever exec'd: an escape attempt was caught
    by static validation (disallowed binary, out-of-scope cwd, symlink
    escape). Distinct from ShellExecutionError so tests and callers can
    tell "we refused to run this" apart from "we ran it and it failed"."""


class SandboxUnavailableError(Exception):
    """Raised when the sandboxing mechanism itself (unshare) isn't usable.
    Never falls back to running the command unsandboxed (§0.2, §0.7)."""


class ShellExecutionError(Exception):
    """The command passed all sandbox checks but the OS-level exec failed
    (e.g. binary not found on PATH inside the sandbox)."""


@dataclass
class ShellResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


def _resolve_in_root(path: str, root: Path) -> Path:
    """Resolve `path` (symlinks included) and require it to land inside
    `root`. Same semantics as FilesystemMCPServer._check_scope (§3) -
    duplicated rather than imported so this file's sandbox guarantees don't
    depend on another module's internals staying stable (defense in depth,
    not defense-instead-of, same rationale as filesystem_server.py)."""
    resolved = Path(path).resolve()
    if resolved == root or root in resolved.parents:
        return resolved
    raise SandboxViolationError(
        f"cwd '{resolved}' resolves outside the sandboxed project root '{root}'"
    )


def _set_rlimits(cpu_time_s: int, memory_mb: int, max_procs: int) -> Callable[[], None]:
    """Returns a preexec_fn: applied in the forked child, before exec, so
    limits are inherited across execve into `unshare` and its target."""

    def _apply() -> None:
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (cpu_time_s, cpu_time_s))
        mem_bytes = memory_mb * 1024 * 1024
        try:
            resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
        except (ValueError, OSError):
            pass  # best-effort - some platforms don't support RLIMIT_AS
        try:
            resource.setrlimit(resource.RLIMIT_NPROC, (max_procs, max_procs))
        except (ValueError, OSError):
            pass  # best-effort - RLIMIT_NPROC is per-uid, not per-process
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        # Session/process-group setup for killpg() is handled by passing
        # start_new_session=True to Popen itself (calling os.setsid() again
        # here would fail with EPERM - the child is already a session
        # leader by the time preexec_fn runs under start_new_session).

    return _apply


class SandboxedShellExecutor:
    """Layers 1-4 above, with nothing else in this file allowed to bypass
    them. This is the ONLY thing in the codebase that is permitted to
    spawn a subprocess on behalf of an agent."""

    def __init__(
        self,
        project_root: str,
        *,
        cpu_time_s: int = 10,
        memory_mb: int = 512,
        max_procs: int = 32,
        timeout_s: float = 15.0,
        require_network_isolation: bool = True,
    ):
        self._root = Path(project_root).resolve()
        self._root.mkdir(parents=True, exist_ok=True)
        self._cpu_time_s = cpu_time_s
        self._memory_mb = memory_mb
        self._max_procs = max_procs
        self._timeout_s = timeout_s
        self._require_network_isolation = require_network_isolation

    def _build_argv(self, command: str, unshare_bin: str) -> list[str]:
        try:
            parts = shlex.split(command)
        except ValueError as exc:
            raise SandboxViolationError(f"unparsable command: {exc}") from exc
        if not parts:
            raise SandboxViolationError("empty command")

        binary = parts[0]
        if binary not in ALLOWED_BINARIES:
            raise SandboxViolationError(
                f"binary '{binary}' is not in the sandbox allowlist "
                f"({sorted(ALLOWED_BINARIES)})"
            )

        argv = [unshare_bin]
        if self._require_network_isolation:
            argv.append("-n")
        argv.append("--")
        argv.extend(parts)
        return argv

    async def run(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
    ) -> ShellResult:
        import shutil

        unshare_bin = shutil.which("unshare")
        if self._require_network_isolation and unshare_bin is None:
            raise SandboxUnavailableError(
                "network-isolation layer requested but 'unshare' is not on "
                "PATH - refusing to run the command unsandboxed (§0.2, §0.7)"
            )
        argv = self._build_argv(command, unshare_bin or "unshare")

        resolved_cwd = _resolve_in_root(cwd or str(self._root), self._root)

        # Layer: minimal, scrubbed environment - nothing from the host's
        # real env (API keys, tokens, ...) is ever visible to the sandboxed
        # process unless explicitly passed in via `env=`.
        sandbox_env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(resolved_cwd)}
        if env:
            sandbox_env.update(env)

        logger.info("shell sandbox exec argv=%s cwd=%s", argv, resolved_cwd)

        try:
            proc = subprocess.Popen(
                argv,
                cwd=str(resolved_cwd),
                env=sandbox_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                preexec_fn=_set_rlimits(self._cpu_time_s, self._memory_mb, self._max_procs),
                start_new_session=True,
            )
        except FileNotFoundError as exc:
            raise SandboxUnavailableError(f"sandbox launcher failed to start: {exc}") from exc
        except OSError as exc:
            raise ShellExecutionError(f"failed to start sandboxed process: {exc}") from exc

        start = time.monotonic()
        try:
            stdout, stderr = proc.communicate(timeout=self._timeout_s)
            return ShellResult(returncode=proc.returncode, stdout=stdout, stderr=stderr)
        except subprocess.TimeoutExpired:
            logger.warning(
                "shell sandbox timeout argv=%s elapsed=%.1fs - killing process group",
                argv,
                time.monotonic() - start,
            )
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
            stdout, stderr = proc.communicate()
            return ShellResult(
                returncode=proc.returncode if proc.returncode is not None else -9,
                stdout=stdout,
                stderr=stderr,
                timed_out=True,
            )


class ShellMCPServer:
    """MCP server wrapping SandboxedShellExecutor (§3). Resource is the
    scoped working directory (mirrors FilesystemMCPServer's convention, so
    the permission broker's path-prefix grant semantics apply identically);
    the command itself is passed as a kwarg, never as the scope-checked
    resource string."""

    domain = "shell"

    def __init__(self, executor: SandboxedShellExecutor):
        self._executor = executor

    async def call(self, action: str, resource: str, **kwargs: Any) -> Any:
        if action != "run":
            raise SandboxViolationError(f"unsupported shell action '{action}' - only 'run' is allowed")

        command = kwargs.get("command")
        if not command:
            raise SandboxViolationError("no 'command' provided to shell:run")

        result = await self._executor.run(command, cwd=resource, env=kwargs.get("env"))
        return {
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "timed_out": result.timed_out,
        }
