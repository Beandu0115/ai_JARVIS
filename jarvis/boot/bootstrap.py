"""
Init/supervisor (Master Prompt §9, §11.2).

A ServiceRegistry that starts named async services and restarts any that
crash, with backoff — the "done when crash-recovery of the init/supervisor
is demonstrated" bar for Phase 0.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Awaitable, Callable

logger = logging.getLogger("jarvis.boot")


class ServiceStatus(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    CRASHED = "crashed"
    RESTARTING = "restarting"


@dataclass
class ServiceHandle:
    name: str
    factory: Callable[[], Awaitable[None]]
    status: ServiceStatus = ServiceStatus.STOPPED
    restart_count: int = 0
    max_restarts: int = 5
    _task: asyncio.Task[None] | None = field(default=None, repr=False)


class ServiceRegistry:
    """Supervises long-running async services; restarts crashed ones with backoff."""

    def __init__(self) -> None:
        self._services: dict[str, ServiceHandle] = {}

    def register(
        self,
        name: str,
        factory: Callable[[], Awaitable[None]],
        max_restarts: int = 5,
    ) -> None:
        self._services[name] = ServiceHandle(name=name, factory=factory, max_restarts=max_restarts)

    def get_status(self, name: str) -> ServiceStatus:
        return self._services[name].status

    async def start(self, name: str) -> None:
        handle = self._services[name]
        handle.status = ServiceStatus.STARTING
        handle._task = asyncio.create_task(self._supervise(handle))
        handle.status = ServiceStatus.RUNNING

    async def start_all(self) -> None:
        for name in self._services:
            await self.start(name)

    async def stop(self, name: str) -> None:
        handle = self._services[name]
        if handle._task:
            handle._task.cancel()
            try:
                await handle._task
            except asyncio.CancelledError:
                pass
        handle.status = ServiceStatus.STOPPED

    async def stop_all(self) -> None:
        for name in list(self._services):
            await self.stop(name)

    async def _supervise(self, handle: ServiceHandle) -> None:
        backoff = 0.5
        while handle.restart_count <= handle.max_restarts:
            try:
                handle.status = ServiceStatus.RUNNING
                await handle.factory()
                handle.status = ServiceStatus.STOPPED
                return
            except asyncio.CancelledError:
                raise
            except Exception:
                handle.restart_count += 1
                handle.status = ServiceStatus.CRASHED
                logger.exception(
                    "service crashed name=%s restart_count=%d",
                    handle.name,
                    handle.restart_count,
                )
                if handle.restart_count > handle.max_restarts:
                    logger.error("service exceeded max_restarts name=%s", handle.name)
                    return
                handle.status = ServiceStatus.RESTARTING
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)
