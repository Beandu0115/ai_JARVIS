import pytest

from jarvis.mcp.gateway.gateway import MCPGateway, ToolExecutionError
from jarvis.mcp.servers.filesystem_server import FilesystemMCPServer
from jarvis.security.permission_broker import PermissionBroker, PermissionDenied, Scope


def test_ungranted_scope_is_denied():
    broker = PermissionBroker()
    denied = not broker.check("agent.research", Scope("filesystem", "write", "/etc"))
    assert denied


def test_granted_scope_is_allowed():
    broker = PermissionBroker()
    broker.grant("agent.coding", Scope("filesystem", "write", "/tmp/project"))
    assert broker.check("agent.coding", Scope("filesystem", "write", "/tmp/project"))


def test_grant_does_not_leak_to_other_agents():
    broker = PermissionBroker()
    broker.grant("agent.coding", Scope("filesystem", "write", "/tmp/project"))
    assert not broker.check("agent.research", Scope("filesystem", "write", "/tmp/project"))


def test_scope_grant_does_not_cover_sibling_directory():
    broker = PermissionBroker()
    broker.grant("agent.coding", Scope("filesystem", "write", "/tmp/project-a"))
    assert not broker.check("agent.coding", Scope("filesystem", "write", "/tmp/project-b"))


def test_enforce_raises_permission_denied_on_out_of_scope_call():
    broker = PermissionBroker()
    with pytest.raises(PermissionDenied):
        broker.enforce("agent.research", Scope("shell", "run", "/"))


@pytest.mark.asyncio
async def test_gateway_rejects_out_of_scope_tool_call(tmp_path):
    """
    This is the Phase 1 'Definition of Done' test from the master prompt:
    an out-of-scope tool call is provably rejected by an automated test,
    not just 'it looks right'.
    """
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    fs_server = FilesystemMCPServer(allowed_roots=[str(tmp_path)])
    gateway.register_server(fs_server)

    # agent.research was never granted anything - every call must be denied.
    with pytest.raises(PermissionDenied):
        await gateway.call(
            agent_id="agent.research",
            domain="filesystem",
            action="write",
            resource=str(tmp_path / "file.txt"),
            content="hello",
        )

    # And the denial must show up in the audit log (§10.5 auditability).
    log = gateway.call_log()
    assert len(log) == 1
    assert log[0].allowed is False


@pytest.mark.asyncio
async def test_gateway_allows_in_scope_tool_call_and_executes(tmp_path):
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    fs_server = FilesystemMCPServer(allowed_roots=[str(tmp_path)])
    gateway.register_server(fs_server)

    broker.grant("agent.coding", Scope("filesystem", "write", str(tmp_path)))

    target = tmp_path / "out.txt"
    result = await gateway.call(
        agent_id="agent.coding",
        domain="filesystem",
        action="write",
        resource=str(target),
        content="hello world",
    )
    assert result["bytes_written"] == len("hello world")
    assert target.read_text() == "hello world"


@pytest.mark.asyncio
async def test_gateway_double_enforcement_blocks_path_outside_server_roots(tmp_path):
    """
    Even if the permission broker grants a wildcard, the filesystem server's
    own directory scope check is a second, independent gate (defense in
    depth) - a bug in one layer must not become a full bypass.
    """
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    fs_server = FilesystemMCPServer(allowed_roots=[str(tmp_path)])
    gateway.register_server(fs_server)

    broker.grant("agent.coding", Scope("filesystem", "write", "*"))

    with pytest.raises(ToolExecutionError):
        await gateway.call(
            agent_id="agent.coding",
            domain="filesystem",
            action="write",
            resource="/etc/passwd",
            content="pwned",
        )


@pytest.mark.asyncio
async def test_gateway_missing_server_raises_visible_error_not_empty_result():
    """§0.2: empty success and real failure must never look the same."""
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    broker.grant("agent.research", Scope("email", "send", "*"))

    with pytest.raises(ToolExecutionError):
        await gateway.call(agent_id="agent.research", domain="email", action="send", resource="*")
