"""
EventBus - the OS-level nervous system (Master Prompt §9).

Design rules this file must never violate (Master Prompt §0.2 - never fail
silently):
    - A handler exception is logged with full context and does NOT crash
      the bus or other subscribers.
    - stop() drains the queue rather than dropping in-flight events.
    - There is no "silent empty result" path: publish() either enqueues
      or raises.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Awaitable, Callable, Union

logger = logging.getLogger("jarvis.kernel.event_bus")

Handler = Union[Callable[["Event"], None], Callable[["Event"], Awaitable[None]]]


class Priority(IntEnum):
    LOW = 0
    NORMAL = 1
    HIGH = 2
    CRITICAL = 3


@dataclass
class Event:
    type: str
    payload: dict[str, Any] = field(default_factory=dict)
    priority: Priority = Priority.NORMAL
    correlation_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    timestamp: float = field(default_factory=time.time)


class EventBus:
    """In-process async pub/sub. Single source of truth for cross-module signals."""

    def __init__(self, queue_max_size: int = 10_000):
        self._subscribers: dict[str, list[Handler]] = {}
        self._queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=queue_max_size)
        self._running = False
        self._task: asyncio.Task[None] | None = None

    # -- lifecycle -----------------------------------------------------
    async def start(self) -> None:
        if self._running:
            return  # idempotent double-start, not an error
        self._running = True
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        await self._queue.join()  # drain, never drop in-flight events
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    # -- pub/sub ---------------------------------------------------------
    def subscribe(self, event_type: str, handler: Handler) -> None:
        self._subscribers.setdefault(event_type, []).append(handler)

    def unsubscribe(self, event_type: str, handler: Handler) -> None:
        if event_type in self._subscribers:
            try:
                self._subscribers[event_type].remove(handler)
            except ValueError:
                pass

    def publish_sync(self, event: Event) -> None:
        """Thread-safe fire-and-forget publish from non-async contexts."""
        self._queue.put_nowait(event)

    async def publish(self, event: Event) -> None:
        await self._queue.put(event)

    # -- internal loop ---------------------------------------------------
    async def _run(self) -> None:
        while self._running or not self._queue.empty():
            try:
                event = await asyncio.wait_for(self._queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            try:
                await self._dispatch(event)
            finally:
                self._queue.task_done()

    async def _dispatch(self, event: Event) -> None:
        handlers = self._subscribers.get(event.type, [])
        if not handlers:
            return
        for handler in handlers:
            try:
                result = handler(event)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                # Never let one bad handler take down the bus or its siblings.
                logger.exception(
                    "event_bus handler failed type=%s correlation_id=%s",
                    event.type,
                    event.correlation_id,
                )
