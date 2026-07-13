"""
Planner/Orchestrator Agent (Master Prompt §5, table row 1).

"Decomposes requests, delegates, tracks progress, merges results" - backed
by an LLM + MoE router, with no MCP servers of its own ("None - internal
delegation only" per the §5 table). The Planner never touches a tool
directly; it only ever calls into *other* agents' already-scoped methods
(registered here as "capabilities"), so it can never accumulate the
blanket access §10.1 explicitly forbids ("No agent, including Planner,
ever gets blanket system access").

Delegation never fails silently as a batch (§0.2 applied to orchestration,
not just tool calls): one subtask raising an exception is caught and
recorded on that `Task`, but never cancels or hides the outcome of its
siblings - `merge_results` always separates completed from failed rather
than collapsing a partial batch into a single ambiguous result.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable

logger = logging.getLogger("jarvis.agents.planner")

Capability = Callable[[dict[str, Any]], Awaitable[Any]]


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


@dataclass
class Task:
    capability: str
    payload: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: TaskStatus = TaskStatus.PENDING
    result: Any = None
    error: str | None = None


class UnknownCapabilityError(Exception):
    """Raised (and recorded on the Task, never swallowed) when a subtask
    names a capability no agent has registered."""


class PlannerAgent:
    def __init__(self, agent_id: str = "agent.planner"):
        self.agent_id = agent_id
        self._capabilities: dict[str, Capability] = {}

    def register_capability(self, name: str, handler: Capability) -> None:
        """A sub-agent (Coding/Research/Analysis/...) exposes one of its own
        already-permission-scoped methods under a capability name the
        Planner can delegate to - e.g. `register_capability("coding.run",
        coding_agent.run_command)`. The Planner itself never gains any new
        MCP scope by doing this; it's just calling an existing bound method."""
        self._capabilities[name] = handler
        logger.info("planner capability registered name=%s", name)

    def decompose(self, requests: list[dict[str, Any]]) -> list[Task]:
        """Turns a list of `{"capability": ..., "payload": {...}}` dicts
        into trackable `Task`s. Decomposition is explicit/declarative here
        rather than LLM-driven - the LLM-planning step (§4.1's LLM class)
        sits in front of this and is expected to produce exactly this shape
        of request list; this method's job is tracking/execution, not
        planning itself."""
        return [Task(capability=r["capability"], payload=r.get("payload", {})) for r in requests]

    async def run(self, tasks: list[Task]) -> list[Task]:
        """Runs every task concurrently. A failure in one task is caught
        and recorded on that task only - `asyncio.gather` is never allowed
        to raise here and take the whole batch down with it."""
        await asyncio.gather(*(self._run_one(t) for t in tasks))
        return tasks

    async def _run_one(self, task: Task) -> None:
        handler = self._capabilities.get(task.capability)
        if handler is None:
            task.status = TaskStatus.FAILED
            task.error = f"no capability registered: '{task.capability}'"
            logger.error("planner task failed: unknown capability=%s", task.capability)
            return

        task.status = TaskStatus.RUNNING
        try:
            task.result = await handler(task.payload)
            task.status = TaskStatus.DONE
        except Exception as exc:
            task.status = TaskStatus.FAILED
            task.error = str(exc)
            logger.warning(
                "planner task failed capability=%s error=%s", task.capability, exc
            )

    def merge_results(self, tasks: list[Task]) -> dict[str, list[Task]]:
        """Never collapses a partial batch into one ambiguous result -
        completed and failed tasks are always reported separately so a
        caller can't mistake 'some subtasks failed' for full success."""
        return {
            "completed": [t for t in tasks if t.status == TaskStatus.DONE],
            "failed": [t for t in tasks if t.status == TaskStatus.FAILED],
        }
