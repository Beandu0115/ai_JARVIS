"""
Notes/Tasks MCP server (Master Prompt §21, Phase 14).

A simple persisted to-do/notes store, deliberately built by reusing
Phase 12's `MemoryStore` rather than inventing a new persistence
mechanism - the same §0.12 rule that already governed `MemoryStore`
itself ("a new persistence subsystem earns its place by reusing what's
already bulletproof, not by inventing a new one"). Notes and tasks are
just memory records with `kind="note"`/`kind="task"` and (for tasks) a
`done`/`due` pair in `metadata` - they get hybrid dense+sparse recall for
free, the same corruption-safe snapshot/backup persistence, and no new
file format to get wrong.

This server is agent-facing MCP surface; `MemoryStore` itself stays an
in-process object an agent can also hold directly (§20.4) - the two uses
share the same backing store without conflicting, exactly like Phase 12
intended when it made `remember()`/`recall()` reusable primitives rather
than agent-only helpers.
"""
from __future__ import annotations

from typing import Any

from jarvis.memory.exceptions import MemoryRecordNotFoundError
from jarvis.memory.store import MemoryRecord, MemoryStore

_NOTE_TASK_KINDS = {"note", "task"}


class NotesTasksError(Exception):
    """Raised for a request this server cannot honor - an unsupported
    action, a completion request against a non-task record, or a lookup
    for an id that was never created. Never a silent no-op (§0.2)."""


class NotesTasksMCPServer:
    domain = "notes_tasks"

    def __init__(self, store: MemoryStore):
        self._store = store

    def _record_to_dict(self, record: MemoryRecord) -> dict[str, Any]:
        return {
            "id": record.id,
            "kind": record.kind,
            "text": record.text,
            "created_at": record.created_at,
            **record.metadata,
        }

    def _find(self, record_id: str) -> Any:
        for vec_record in self._store.vector_store.records():
            if vec_record.id == record_id:
                return vec_record
        return None

    async def call(self, action: str, resource: str, **kwargs: Any) -> Any:
        if action == "create_note":
            text = kwargs.get("text", resource)
            record = self._store.remember(text, kind="note", source=kwargs.get("source", "user"))
            return self._record_to_dict(record)

        if action == "create_task":
            text = kwargs.get("text", resource)
            metadata = {"done": False, "due": kwargs.get("due")}
            # Phase 24 (§25): optional scheduling metadata - additive,
            # only set when the caller actually provides it, so every
            # existing create_task call site (no cron/confirmation
            # concept at all) keeps working unchanged (§0.11).
            for optional_key in (
                "cron", "requires_confirmation", "action_channel", "action_type",
                "action_payload", "notify_message", "channels",
            ):
                if optional_key in kwargs:
                    metadata[optional_key] = kwargs[optional_key]
            record = self._store.remember(
                text, kind="task", source=kwargs.get("source", "user"), metadata=metadata
            )
            return self._record_to_dict(record)

        if action == "complete_task":
            vec_record = self._find(resource)
            if vec_record is None:
                raise NotesTasksError(f"no note/task with id '{resource}'")
            if vec_record.chunk_type != "task":
                raise NotesTasksError(f"record '{resource}' is a {vec_record.chunk_type!r}, not a task")
            new_metadata = {**vec_record.metadata, "done": True}
            self._store.vector_store.upsert(
                record_id=vec_record.id,
                text=vec_record.text,
                source=vec_record.source,
                chunk_type="task",
                metadata=new_metadata,
            )
            self._store.bm25.upsert(doc_id=vec_record.id, text=vec_record.text, source=vec_record.source)
            return {"id": vec_record.id, "done": True}

        if action == "list":
            kind_filter = kwargs.get("kind")
            if kind_filter is not None and kind_filter not in _NOTE_TASK_KINDS:
                raise NotesTasksError(f"unsupported kind filter '{kind_filter}' (known: note, task)")
            results = []
            for vec_record in self._store.vector_store.records():
                if vec_record.chunk_type not in _NOTE_TASK_KINDS:
                    continue
                if kind_filter is not None and vec_record.chunk_type != kind_filter:
                    continue
                results.append(
                    {
                        "id": vec_record.id,
                        "kind": vec_record.chunk_type,
                        "text": vec_record.text,
                        "created_at": vec_record.ingested_at,
                        **vec_record.metadata,
                    }
                )
            return results

        if action == "delete":
            try:
                self._store.forget(resource)
            except MemoryRecordNotFoundError as exc:
                raise NotesTasksError(str(exc)) from exc
            return {"deleted": resource}

        raise NotesTasksError(
            f"unsupported action '{action}' (known: create_note, create_task, "
            "complete_task, list, delete)"
        )
