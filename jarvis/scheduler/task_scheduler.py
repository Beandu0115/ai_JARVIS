"""
`TaskScheduler` (Master Prompt Phase 24, §25).

Fires stored tasks from Phase 14's `NotesTasksMCPServer` on a cron-style
schedule (§scheduler/cron.py) and routes the result through a
`NotificationRouter` (§notifications/router.py). Reuses `ServiceRegistry`'s
supervised-service pattern (Phase 0, `jarvis/boot/bootstrap.py`) for
running the poll loop as a long-lived process - not a new process-
management layer (§0.12).

A scheduled task is just a `notes_tasks` record of kind `task` whose
metadata carries a `cron` expression. Two kinds of scheduled task,
distinguished by metadata `requires_confirmation`:

  - Informational (`requires_confirmation` absent/False): the scheduler
    fires a `NotificationRouter.notify()` directly - a reminder, not a
    real-world action, so there is nothing for `ConfirmationQueue` to gate.
  - Action-triggering (`requires_confirmation: True`): scheduling is a
    *trigger*, never a bypass of §0.2/§10.2's confirmation rule - the
    scheduler submits the action to `ConfirmationQueue` and stops there;
    a human still has to approve it before anything happens for real,
    exactly like Communication Agent's own `confirm_send`.

Every fire - success, pending-confirmation, or failure - produces a
`ScheduledRun` record. A missed/failed run is a logged, typed error in
that list, never a silent skip (§0.2): one task's failure never prevents
the rest of that tick's due tasks from running, mirroring the same
per-item isolation `NotificationRouter.notify` and Phase 23's
`EmailMCPServer.triage` already use.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from jarvis.notifications.router import NotificationRouter
from jarvis.scheduler.cron import InvalidCronExpressionError, cron_matches
from jarvis.security.confirmation_queue import ConfirmationQueue

logger = logging.getLogger("jarvis.scheduler.task_scheduler")


@dataclass
class ScheduledRun:
    task_id: str
    fired_at: float
    status: str  # "ok" | "pending_confirmation" | "error"
    detail: Any = None
    error: str | None = None


class TaskScheduler:
    """Polls `notes_tasks` on every `tick()`, firing any task whose `cron`
    metadata matches `now`. `tick()` is a pure-ish async step the caller
    (or `run_forever`, registered with a `ServiceRegistry`) drives - kept
    separate from the loop itself so tests can call `tick()` directly with
    a fixed `now` rather than waiting on real wall-clock time."""

    def __init__(
        self,
        *,
        notes_tasks: Any,
        confirmation_queue: ConfirmationQueue,
        notification_router: NotificationRouter,
        agent_id: str = "system.scheduler",
        poll_interval_s: float = 60.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._notes_tasks = notes_tasks
        self._confirmation_queue = confirmation_queue
        self._notification_router = notification_router
        self._agent_id = agent_id
        self._poll_interval_s = poll_interval_s
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._last_fired: dict[str, str] = {}  # task_id -> "YYYY-mm-ddTHH:MM" already fired this minute

    async def tick(self, now: datetime | None = None) -> list[ScheduledRun]:
        when = now if now is not None else self._clock()
        minute_key = when.strftime("%Y-%m-%dT%H:%M")

        tasks = await self._notes_tasks.call("list", resource="", kind="task")
        runs: list[ScheduledRun] = []

        for task in tasks:
            if task.get("done"):
                continue
            cron_expr = task.get("cron")
            if not cron_expr:
                continue  # a plain (non-scheduled) task - nothing to fire

            task_id = task["id"]
            if self._last_fired.get(task_id) == minute_key:
                continue  # already fired for this exact minute - no double-fire on a slow poller

            try:
                due = cron_matches(cron_expr, when)
            except InvalidCronExpressionError as exc:
                logger.error("scheduled task has invalid cron expression id=%s error=%s", task_id, exc)
                runs.append(ScheduledRun(task_id=task_id, fired_at=time.time(), status="error", error=str(exc)))
                continue

            if not due:
                continue

            self._last_fired[task_id] = minute_key
            runs.append(await self._fire(task))

        return runs

    async def _fire(self, task: dict[str, Any]) -> ScheduledRun:
        task_id = task["id"]
        try:
            if task.get("requires_confirmation"):
                record = self._confirmation_queue.submit(
                    agent_id=self._agent_id,
                    channel=task.get("action_channel", "scheduled_task"),
                    action=task.get("action_type", "run"),
                    summary=f"Scheduled task due: {task.get('text', task_id)!r}",
                    payload={"task_id": task_id, **task.get("action_payload", {})},
                )
                logger.info("scheduled task submitted for confirmation task_id=%s pending_id=%s", task_id, record.id)
                return ScheduledRun(
                    task_id=task_id, fired_at=time.time(), status="pending_confirmation",
                    detail={"pending_id": record.id},
                )

            results = await self._notification_router.notify(
                subject=task.get("text", "Scheduled reminder"),
                message=task.get("notify_message", task.get("text", "")),
                channels=task.get("channels"),
            )
            failed = [r for r in results if not r.ok]
            if failed and len(failed) == len(results):
                # Every channel failed - the run itself is a failure, not
                # a quiet success (§0.2); still returns per-channel detail.
                error = "; ".join(f"{r.channel}: {r.error}" for r in failed)
                logger.error("scheduled task notify failed on every channel task_id=%s error=%s", task_id, error)
                return ScheduledRun(task_id=task_id, fired_at=time.time(), status="error", error=error, detail=results)

            logger.info("scheduled task fired task_id=%s", task_id)
            return ScheduledRun(task_id=task_id, fired_at=time.time(), status="ok", detail=results)
        except Exception as exc:
            # Anything unexpected (a malformed task record, a gateway
            # error, ...) is still a typed, logged ScheduledRun - never an
            # exception that silently kills the whole tick for every other
            # due task (see `tick`'s per-task try/except boundary above).
            logger.exception("scheduled task fire raised task_id=%s", task_id)
            return ScheduledRun(task_id=task_id, fired_at=time.time(), status="error", error=str(exc))

    async def run_forever(self) -> None:
        """The `ServiceRegistry`-supervised loop body - an unhandled
        exception here propagates out and lets `ServiceRegistry._supervise`
        restart it with backoff (Phase 0's existing crash-recovery
        behavior), rather than this module reimplementing its own restart
        logic (§0.12)."""
        while True:
            await self.tick()
            await asyncio.sleep(self._poll_interval_s)
