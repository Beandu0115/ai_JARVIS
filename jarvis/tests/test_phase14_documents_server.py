"""
Phase 14 (Master Prompt §21): Documents MCP server.

Mirrors `test_phase1_mcp_permission_broker.py`'s contract-triad shape for
`FilesystemMCPServer`, applied to `DocumentsMCPServer`: in-scope success,
out-of-scope rejection (both at the gateway/broker layer and via this
server's own double-enforced path + extension checks), and a forced
failure producing a visible typed exception rather than an empty/None
result (§0.2, §15.1 layer 2).
"""
from __future__ import annotations

import pytest

from jarvis.mcp.gateway.gateway import MCPGateway, ToolExecutionError
from jarvis.mcp.servers.documents_server import DocumentsAccessError, DocumentsMCPServer
from jarvis.security.permission_broker import PermissionBroker, PermissionDenied, Scope


@pytest.mark.asyncio
async def test_gateway_allows_in_scope_write_read_roundtrip(tmp_path):
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(DocumentsMCPServer(allowed_roots=[str(tmp_path)]))
    broker.grant("agent.coding", Scope("documents", "write", str(tmp_path)))
    broker.grant("agent.coding", Scope("documents", "read", str(tmp_path)))

    target = tmp_path / "notes.md"
    write_result = await gateway.call(
        agent_id="agent.coding", domain="documents", action="write",
        resource=str(target), content="# Hello\n",
    )
    assert write_result["bytes_written"] == len("# Hello\n")

    read_back = await gateway.call(
        agent_id="agent.coding", domain="documents", action="read", resource=str(target)
    )
    assert read_back == "# Hello\n"


@pytest.mark.asyncio
async def test_append_action_extends_existing_document(tmp_path):
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(DocumentsMCPServer(allowed_roots=[str(tmp_path)]))
    broker.grant("agent.coding", Scope("documents", "write", str(tmp_path)))
    broker.grant("agent.coding", Scope("documents", "append", str(tmp_path)))
    broker.grant("agent.coding", Scope("documents", "read", str(tmp_path)))

    target = tmp_path / "log.md"
    await gateway.call(agent_id="agent.coding", domain="documents", action="write", resource=str(target), content="line one\n")
    await gateway.call(agent_id="agent.coding", domain="documents", action="append", resource=str(target), content="line two\n")

    content = await gateway.call(agent_id="agent.coding", domain="documents", action="read", resource=str(target))
    assert content == "line one\nline two\n"


@pytest.mark.asyncio
async def test_gateway_rejects_out_of_scope_document_call(tmp_path):
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(DocumentsMCPServer(allowed_roots=[str(tmp_path)]))
    # agent.research was never granted documents access.
    with pytest.raises(PermissionDenied):
        await gateway.call(
            agent_id="agent.research", domain="documents", action="write",
            resource=str(tmp_path / "x.md"), content="hi",
        )


@pytest.mark.asyncio
async def test_server_double_enforces_path_outside_allowed_roots(tmp_path):
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(DocumentsMCPServer(allowed_roots=[str(tmp_path)]))
    broker.grant("agent.coding", Scope("documents", "write", "*"))

    with pytest.raises(ToolExecutionError):
        await gateway.call(
            agent_id="agent.coding", domain="documents", action="write",
            resource="/etc/passwd.md", content="pwned",
        )


@pytest.mark.asyncio
async def test_server_rejects_non_document_extensions(tmp_path):
    """A Documents server for markdown/text co-editing has no business
    writing binaries - structurally enforced, not just documented."""
    server = DocumentsMCPServer(allowed_roots=[str(tmp_path)])
    with pytest.raises(DocumentsAccessError):
        await server.call("write", str(tmp_path / "image.png"), content="not text")


@pytest.mark.asyncio
async def test_read_nonexistent_document_raises_typed_error_not_empty_string(tmp_path):
    server = DocumentsMCPServer(allowed_roots=[str(tmp_path)])
    with pytest.raises(DocumentsAccessError):
        await server.call("read", str(tmp_path / "missing.md"))


@pytest.mark.asyncio
async def test_list_only_returns_document_extensions(tmp_path):
    (tmp_path / "a.md").write_text("a")
    (tmp_path / "b.txt").write_text("b")
    (tmp_path / "c.png").write_bytes(b"\x89PNG")

    server = DocumentsMCPServer(allowed_roots=[str(tmp_path)])
    listed = await server.call("list", str(tmp_path))
    names = {p.split("/")[-1] for p in listed}
    assert names == {"a.md", "b.txt"}
