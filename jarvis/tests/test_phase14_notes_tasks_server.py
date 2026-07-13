"""
Phase 14 (Master Prompt §21): Notes/Tasks MCP server.

Built directly on Phase 12's already-tested `MemoryStore` (§0.12) - these
tests focus on the notes/tasks-specific behavior this server adds
(kind filtering, task completion, the versioning-free "bookkeeping
update" to `done`) plus the same contract triad every other MCP server
here is held to: in-scope success (at the gateway), out-of-scope
rejection, and a forced failure (completing a nonexistent task, deleting
twice) producing a typed exception rather than a silent no-op (§0.2).
"""
from __future__ import annotations

import pytest

from jarvis.mcp.gateway.gateway import MCPGateway
from jarvis.mcp.servers.notes_tasks_server import NotesTasksError, NotesTasksMCPServer
from jarvis.memory.store import MemoryStore
from jarvis.security.permission_broker import PermissionBroker, PermissionDenied, Scope


@pytest.mark.asyncio
async def test_gateway_in_scope_create_and_list_note():
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(NotesTasksMCPServer(MemoryStore()))
    broker.grant("agent.communication", Scope("notes_tasks", "create_note", "*"))
    broker.grant("agent.communication", Scope("notes_tasks", "list", "*"))

    created = await gateway.call(
        agent_id="agent.communication", domain="notes_tasks", action="create_note",
        resource="", text="buy milk",
    )
    assert created["kind"] == "note"

    listed = await gateway.call(
        agent_id="agent.communication", domain="notes_tasks", action="list", resource="*"
    )
    assert any(item["text"] == "buy milk" for item in listed)


@pytest.mark.asyncio
async def test_gateway_rejects_out_of_scope_notes_tasks_call():
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(NotesTasksMCPServer(MemoryStore()))
    with pytest.raises(PermissionDenied):
        await gateway.call(
            agent_id="agent.research", domain="notes_tasks", action="create_note",
            resource="", text="should be denied",
        )


@pytest.mark.asyncio
async def test_complete_task_marks_done_without_new_id():
    server = NotesTasksMCPServer(MemoryStore())
    created = await server.call("create_task", "", text="ship phase 14", due="2026-08-01")
    assert created["done"] is False

    completed = await server.call("complete_task", created["id"])
    assert completed["done"] is True
    assert completed["id"] == created["id"]  # bookkeeping update, not a new record

    listed = await server.call("list", "*", kind="task")
    matching = [t for t in listed if t["id"] == created["id"]]
    assert len(matching) == 1
    assert matching[0]["done"] is True
    assert matching[0]["due"] == "2026-08-01"


@pytest.mark.asyncio
async def test_complete_task_on_unknown_id_raises_typed_error():
    server = NotesTasksMCPServer(MemoryStore())
    with pytest.raises(NotesTasksError):
        await server.call("complete_task", "does-not-exist")


@pytest.mark.asyncio
async def test_complete_task_on_a_note_raises_typed_error():
    server = NotesTasksMCPServer(MemoryStore())
    note = await server.call("create_note", "", text="just a note")
    with pytest.raises(NotesTasksError):
        await server.call("complete_task", note["id"])


@pytest.mark.asyncio
async def test_delete_unknown_id_raises_typed_error_not_silent_noop():
    server = NotesTasksMCPServer(MemoryStore())
    with pytest.raises(NotesTasksError):
        await server.call("delete", "never-created")


@pytest.mark.asyncio
async def test_list_kind_filter_separates_notes_from_tasks():
    server = NotesTasksMCPServer(MemoryStore())
    await server.call("create_note", "", text="a note")
    await server.call("create_task", "", text="a task")

    notes = await server.call("list", "*", kind="note")
    tasks = await server.call("list", "*", kind="task")
    assert [n["text"] for n in notes] == ["a note"]
    assert [t["text"] for t in tasks] == ["a task"]


@pytest.mark.asyncio
async def test_unsupported_action_raises_typed_error():
    server = NotesTasksMCPServer(MemoryStore())
    with pytest.raises(NotesTasksError):
        await server.call("do_something_unknown", "*")
