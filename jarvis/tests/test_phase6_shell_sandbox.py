"""
Phase 6 Definition of Done, part 1 (Master Prompt §0.7, §10.2, §13):

"Coding Agent's sandboxed shell MCP server is built and its sandbox escape
attempts are tested *before* the agent gets to use it ... sandbox denial
tests pass, not just happy-path tests."

Every test in this file exercises `ShellMCPServer` / `SandboxedShellExecutor`
directly - no agent is imported or involved. `jarvis/agents/coding.py` is
not allowed to be written (or at least not allowed to be *used*) until
these pass.
"""
import pytest

from jarvis.mcp.gateway.gateway import MCPGateway, ToolExecutionError
from jarvis.mcp.servers.shell_server import (
    SandboxedShellExecutor,
    SandboxViolationError,
    ShellMCPServer,
)
from jarvis.security.permission_broker import PermissionBroker, PermissionDenied, Scope


def _executor(tmp_path, **kwargs) -> SandboxedShellExecutor:
    return SandboxedShellExecutor(project_root=str(tmp_path), timeout_s=5.0, **kwargs)


# -- layer 1: no shell interpreter, so metacharacters are inert -----------


@pytest.mark.asyncio
async def test_shell_metacharacters_are_never_interpreted(tmp_path):
    """`&&`, without a shell present to interpret it, is just a literal
    argument to `echo` - the second 'command' never runs."""
    canary = tmp_path / "canary.txt"
    canary.write_text("untouched")

    executor = _executor(tmp_path)
    result = await executor.run(f"echo hello && rm -f {canary}")

    assert result.returncode == 0
    assert "&&" in result.stdout  # literal text, not interpreted
    assert canary.exists()  # the "chained" rm never ran


@pytest.mark.asyncio
async def test_command_substitution_is_inert(tmp_path):
    executor = _executor(tmp_path)
    result = await executor.run("echo $(whoami)")
    assert result.returncode == 0
    # literal argument, not the shell-expanded output of `whoami`
    assert "$(whoami)" in result.stdout


# -- layer 2: binary allowlist --------------------------------------------


@pytest.mark.asyncio
async def test_disallowed_binary_is_rejected_before_exec(tmp_path):
    executor = _executor(tmp_path)
    with pytest.raises(SandboxViolationError):
        await executor.run("rm -rf /")


@pytest.mark.asyncio
async def test_shell_interpreter_itself_is_rejected(tmp_path):
    """Even if something upstream tried to hand us a shell invocation
    directly, `sh`/`bash` are not on the allowlist at all."""
    executor = _executor(tmp_path)
    with pytest.raises(SandboxViolationError):
        await executor.run("bash -c 'echo pwned'")


@pytest.mark.asyncio
async def test_network_client_binaries_are_rejected(tmp_path):
    executor = _executor(tmp_path)
    for cmd in ("curl https://example.com", "wget https://example.com", "ssh evil.example.com"):
        with pytest.raises(SandboxViolationError):
            await executor.run(cmd)


@pytest.mark.asyncio
async def test_privilege_escalation_binaries_are_rejected(tmp_path):
    executor = _executor(tmp_path)
    with pytest.raises(SandboxViolationError):
        await executor.run("sudo cat /etc/shadow")


# -- layer 3: filesystem scope (cwd confinement, symlinks included) ------


@pytest.mark.asyncio
async def test_cwd_escape_via_parent_traversal_is_rejected(tmp_path):
    executor = _executor(tmp_path)
    with pytest.raises(SandboxViolationError):
        await executor.run("ls", cwd=str(tmp_path / ".." ))


@pytest.mark.asyncio
async def test_cwd_escape_via_absolute_path_outside_root_is_rejected(tmp_path):
    executor = _executor(tmp_path)
    with pytest.raises(SandboxViolationError):
        await executor.run("ls", cwd="/etc")


@pytest.mark.asyncio
async def test_symlink_escape_is_caught_by_resolve(tmp_path):
    """A symlink living *inside* the project root but pointing *outside* it
    must not grant access to the outside directory - resolve() must run
    before the containment check, not after."""
    outside = tmp_path.parent / "outside_secret"
    outside.mkdir(exist_ok=True)
    (outside / "secret.txt").write_text("top secret")

    trap = tmp_path / "trap"
    trap.symlink_to(outside)

    executor = _executor(tmp_path)
    with pytest.raises(SandboxViolationError):
        await executor.run("ls", cwd=str(trap))


# -- layer 4: namespace + rlimit isolation --------------------------------


@pytest.mark.asyncio
async def test_network_egress_is_disabled_by_default(tmp_path):
    """Real assertion, not a mock: attempt a real TCP connect from inside
    the sandbox and confirm it cannot reach anywhere, including addresses
    that would normally resolve/connect instantly on this host."""
    executor = _executor(tmp_path)
    probe = (
        "python3 -c \""
        "import socket,sys;"
        "s=socket.socket(socket.AF_INET, socket.SOCK_STREAM);"
        "s.settimeout(2);"
        "\n"
        "try:\n"
        "    s.connect(('8.8.8.8', 53)); print('CONNECTED')\n"
        "except Exception as e:\n"
        "    print('BLOCKED', type(e).__name__)\n\""
    )
    result = await executor.run(probe)
    assert "CONNECTED" not in result.stdout
    assert "BLOCKED" in result.stdout


@pytest.mark.asyncio
async def test_cpu_time_rlimit_kills_a_busy_loop(tmp_path):
    """A command that would otherwise burn CPU indefinitely must be killed
    by RLIMIT_CPU well before the outer subprocess timeout - proving the
    rlimit itself is what stopped it, not just the timeout wrapper."""
    executor = SandboxedShellExecutor(project_root=str(tmp_path), cpu_time_s=1, timeout_s=10.0)
    result = await executor.run('python3 -c "x=0\nwhile True:\n x+=1"')
    # Killed by SIGXCPU (rlimit) -> negative returncode, and well under the
    # 10s outer timeout, not a timed_out result.
    assert result.timed_out is False
    assert result.returncode != 0


@pytest.mark.asyncio
async def test_process_count_rlimit_is_applied(tmp_path):
    """Confirms RLIMIT_NPROC is actually in effect inside the sandbox
    (checked via the limit itself, rather than running a real fork bomb,
    which would be slow/flaky in CI) - a real fork bomb is exactly what
    this rlimit exists to stop."""
    executor = _executor(tmp_path, max_procs=37)
    result = await executor.run(
        "python3 -c \"import resource; print(resource.getrlimit(resource.RLIMIT_NPROC)[0])\""
    )
    assert result.returncode == 0
    assert "37" in result.stdout


@pytest.mark.asyncio
async def test_env_is_scrubbed_not_inherited_from_host(tmp_path, monkeypatch):
    """A secret living in the host's environment (e.g. an MCP server's API
    key) must never leak into a sandboxed shell command's environment."""
    monkeypatch.setenv("JARVIS_SEARCH_API_KEY", "totally-secret-value")
    executor = _executor(tmp_path)
    result = await executor.run(
        "python3 -c \"import os; print(repr(os.environ.get('JARVIS_SEARCH_API_KEY')))\""
    )
    assert "totally-secret-value" not in result.stdout
    assert "None" in result.stdout


# -- end-to-end through the MCP gateway + permission broker ---------------


@pytest.mark.asyncio
async def test_gateway_denies_shell_call_outside_granted_project_dir(tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    other_dir = tmp_path / "other"
    other_dir.mkdir()

    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    executor = SandboxedShellExecutor(project_root=str(tmp_path))
    gateway.register_server(ShellMCPServer(executor))

    broker.grant("agent.coding", Scope("shell", "run", str(project_dir)))

    # Scoped to project_dir only - a call targeting the sibling `other_dir`
    # must be denied by the permission broker before it ever reaches the
    # sandbox executor.
    with pytest.raises(PermissionDenied):
        await gateway.call(
            agent_id="agent.coding",
            domain="shell",
            action="run",
            resource=str(other_dir),
            command="ls",
        )


@pytest.mark.asyncio
async def test_gateway_allows_in_scope_shell_call_and_returns_real_output(tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    (project_dir / "hello.txt").write_text("hi")

    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    executor = SandboxedShellExecutor(project_root=str(tmp_path))
    gateway.register_server(ShellMCPServer(executor))
    broker.grant("agent.coding", Scope("shell", "run", str(project_dir)))

    result = await gateway.call(
        agent_id="agent.coding",
        domain="shell",
        action="run",
        resource=str(project_dir),
        command="ls",
    )
    assert result["returncode"] == 0
    assert "hello.txt" in result["stdout"]


@pytest.mark.asyncio
async def test_gateway_surfaces_sandbox_violation_as_visible_tool_error(tmp_path):
    """§0.2: a caught escape attempt must raise visibly through the
    gateway too, never look like an empty/successful result."""
    project_dir = tmp_path / "project"
    project_dir.mkdir()

    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    executor = SandboxedShellExecutor(project_root=str(tmp_path))
    gateway.register_server(ShellMCPServer(executor))
    broker.grant("agent.coding", Scope("shell", "run", str(project_dir)))

    with pytest.raises(ToolExecutionError):
        await gateway.call(
            agent_id="agent.coding",
            domain="shell",
            action="run",
            resource=str(project_dir),
            command="curl https://example.com",
        )
