"""
Phase 24 (§25): Scheduled/cron agent tasks + multi-channel notifications.

Definition of Done this file proves:
  1. A scheduled task that triggers a real-world action still goes
     through `ConfirmationQueue` before executing - scheduling is a
     trigger, never a bypass of §0.2/§10.2's confirmation rule.
  2. A missed/failed scheduled run produces a typed, logged error, never
     a silent skip.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from jarvis.mcp.servers.notes_tasks_server import NotesTasksMCPServer
from jarvis.memory.store import MemoryStore
from jarvis.notifications.router import BrowserChannel, NotificationResult, NotificationRouter
from jarvis.scheduler.cron import InvalidCronExpressionError, cron_matches
from jarvis.scheduler.task_scheduler import TaskScheduler
from jarvis.security.confirmation_queue import ConfirmationQueue


# ---------------------------------------------------------------------------
# cron matcher
# ---------------------------------------------------------------------------


def test_cron_matches_wildcard_every_minute():
    when = datetime(2026, 7, 12, 9, 30)
    assert cron_matches("* * * * *", when)


def test_cron_matches_specific_time():
    when = datetime(2026, 7, 12, 9, 30)
    assert cron_matches("30 9 * * *", when)
    assert not cron_matches("31 9 * * *", when)


def test_cron_matches_step_expression():
    when = datetime(2026, 7, 12, 9, 15)
    assert cron_matches("*/15 * * * *", when)
    assert not cron_matches("*/20 * * * *", when)


def test_cron_matches_weekday():
    sunday = datetime(2026, 7, 12, 9, 0)  # 2026-07-12 is a Sunday
    assert cron_matches("0 9 * * 6", sunday)  # weekday()==6 for Sunday
    assert not cron_matches("0 9 * * 0", sunday)


def test_invalid_cron_expression_raises_typed_error():
    with pytest.raises(InvalidCronExpressionError):
        cron_matches("not a cron string", datetime.now())


def test_invalid_cron_field_count_raises():
    with pytest.raises(InvalidCronExpressionError):
        cron_matches("* * *", datetime.now())


# ---------------------------------------------------------------------------
# NotificationRouter - per-channel failure isolation
# ---------------------------------------------------------------------------


class FailingChannel:
    name = "flaky"

    async def send(self, subject, message):
        raise RuntimeError("channel unreachable")


@pytest.mark.asyncio
async def test_notification_router_isolates_one_failing_channel():
    router = NotificationRouter()
    router.register(BrowserChannel())
    router.register(FailingChannel())

    results = await router.notify("subject", "message")
    by_channel = {r.channel: r for r in results}
    assert by_channel["browser"].ok is True
    assert by_channel["flaky"].ok is False
    assert by_channel["flaky"].error


@pytest.mark.asyncio
async def test_notification_router_unregistered_channel_is_typed_error_not_silent():
    router = NotificationRouter()
    results = await router.notify("s", "m", channels=["nope"])
    assert results == [NotificationResult(channel="nope", ok=False, error="unregistered channel 'nope'")]


# ---------------------------------------------------------------------------
# TaskScheduler
# ---------------------------------------------------------------------------


def _notes_tasks() -> NotesTasksMCPServer:
    return NotesTasksMCPServer(store=MemoryStore())


@pytest.mark.asyncio
async def test_due_informational_task_fires_notification_not_confirmation(tmp_path):
    notes = _notes_tasks()
    await notes.call("create_task", "", text="Water the plants", cron="0 9 * * *")

    router = NotificationRouter()
    browser = BrowserChannel()
    router.register(browser)
    queue = ConfirmationQueue(render_path=tmp_path / "pending.html")
    scheduler = TaskScheduler(notes_tasks=notes, confirmation_queue=queue, notification_router=router)

    runs = await scheduler.tick(now=datetime(2026, 7, 12, 9, 0, tzinfo=timezone.utc))
    assert len(runs) == 1
    assert runs[0].status == "ok"
    assert len(browser.pending()) == 1
    assert queue.list_pending() == []  # informational task never touches the confirmation queue


@pytest.mark.asyncio
async def test_due_action_task_requires_confirmation_before_executing(tmp_path):
    notes = _notes_tasks()
    await notes.call(
        "create_task", "", text="Send weekly report", cron="0 9 * * *",
        requires_confirmation=True, action_channel="email", action_type="send_draft",
        action_payload={"to": "boss@example.com", "draft_id": "draft-1"},
    )

    router = NotificationRouter()
    executed = {"called": False}

    class TrackingChannel:
        name = "email"

        async def send(self, subject, message):
            executed["called"] = True
            return {}

    router.register(TrackingChannel())
    queue = ConfirmationQueue(render_path=tmp_path / "pending.html")
    scheduler = TaskScheduler(notes_tasks=notes, confirmation_queue=queue, notification_router=router)

    runs = await scheduler.tick(now=datetime(2026, 7, 12, 9, 0, tzinfo=timezone.utc))
    assert len(runs) == 1
    assert runs[0].status == "pending_confirmation"
    assert not executed["called"]  # scheduling never bypasses confirmation
    pending = queue.list_pending()
    assert len(pending) == 1
    assert pending[0].payload["to"] == "boss@example.com"


@pytest.mark.asyncio
async def test_not_due_task_does_not_fire(tmp_path):
    notes = _notes_tasks()
    await notes.call("create_task", "", text="Nightly backup", cron="0 3 * * *")
    router = NotificationRouter()
    router.register(BrowserChannel())
    queue = ConfirmationQueue(render_path=tmp_path / "pending.html")
    scheduler = TaskScheduler(notes_tasks=notes, confirmation_queue=queue, notification_router=router)

    runs = await scheduler.tick(now=datetime(2026, 7, 12, 9, 0, tzinfo=timezone.utc))
    assert runs == []


@pytest.mark.asyncio
async def test_task_without_cron_is_never_scheduled(tmp_path):
    notes = _notes_tasks()
    await notes.call("create_task", "", text="Ordinary one-off task")
    router = NotificationRouter()
    router.register(BrowserChannel())
    queue = ConfirmationQueue(render_path=tmp_path / "pending.html")
    scheduler = TaskScheduler(notes_tasks=notes, confirmation_queue=queue, notification_router=router)

    runs = await scheduler.tick(now=datetime(2026, 7, 12, 9, 0, tzinfo=timezone.utc))
    assert runs == []


@pytest.mark.asyncio
async def test_all_channels_failing_produces_typed_error_run_not_silent_skip(tmp_path):
    notes = _notes_tasks()
    await notes.call("create_task", "", text="Reminder", cron="0 9 * * *")

    router = NotificationRouter()
    router.register(FailingChannel())
    queue = ConfirmationQueue(render_path=tmp_path / "pending.html")
    scheduler = TaskScheduler(notes_tasks=notes, confirmation_queue=queue, notification_router=router)

    runs = await scheduler.tick(now=datetime(2026, 7, 12, 9, 0, tzinfo=timezone.utc))
    assert len(runs) == 1
    assert runs[0].status == "error"
    assert runs[0].error


@pytest.mark.asyncio
async def test_completed_task_is_never_fired_again(tmp_path):
    notes = _notes_tasks()
    created = await notes.call("create_task", "", text="One time", cron="0 9 * * *")
    await notes.call("complete_task", created["id"])

    router = NotificationRouter()
    router.register(BrowserChannel())
    queue = ConfirmationQueue(render_path=tmp_path / "pending.html")
    scheduler = TaskScheduler(notes_tasks=notes, confirmation_queue=queue, notification_router=router)

    runs = await scheduler.tick(now=datetime(2026, 7, 12, 9, 0, tzinfo=timezone.utc))
    assert runs == []


@pytest.mark.asyncio
async def test_invalid_cron_on_a_stored_task_is_a_typed_error_not_a_crash(tmp_path):
    notes = _notes_tasks()
    await notes.call("create_task", "", text="Broken schedule", cron="garbage")

    router = NotificationRouter()
    router.register(BrowserChannel())
    queue = ConfirmationQueue(render_path=tmp_path / "pending.html")
    scheduler = TaskScheduler(notes_tasks=notes, confirmation_queue=queue, notification_router=router)

    runs = await scheduler.tick(now=datetime(2026, 7, 12, 9, 0, tzinfo=timezone.utc))
    assert len(runs) == 1
    assert runs[0].status == "error"
    assert runs[0].error


@pytest.mark.asyncio
async def test_one_task_erroring_never_blocks_other_due_tasks(tmp_path):
    notes = _notes_tasks()
    await notes.call("create_task", "", text="Broken", cron="not valid")
    await notes.call("create_task", "", text="Healthy", cron="0 9 * * *")

    router = NotificationRouter()
    router.register(BrowserChannel())
    queue = ConfirmationQueue(render_path=tmp_path / "pending.html")
    scheduler = TaskScheduler(notes_tasks=notes, confirmation_queue=queue, notification_router=router)

    runs = await scheduler.tick(now=datetime(2026, 7, 12, 9, 0, tzinfo=timezone.utc))
    statuses = {r.task_id: r.status for r in runs}
    assert len(runs) == 2
    assert "error" in statuses.values()
    assert "ok" in statuses.values()


@pytest.mark.asyncio
async def test_same_minute_does_not_double_fire(tmp_path):
    notes = _notes_tasks()
    await notes.call("create_task", "", text="Once per minute", cron="* * * * *")
    router = NotificationRouter()
    browser = BrowserChannel()
    router.register(browser)
    queue = ConfirmationQueue(render_path=tmp_path / "pending.html")
    scheduler = TaskScheduler(notes_tasks=notes, confirmation_queue=queue, notification_router=router)

    now = datetime(2026, 7, 12, 9, 0, 5, tzinfo=timezone.utc)
    later_same_minute = datetime(2026, 7, 12, 9, 0, 45, tzinfo=timezone.utc)

    runs1 = await scheduler.tick(now=now)
    runs2 = await scheduler.tick(now=later_same_minute)
    assert len(runs1) == 1
    assert runs2 == []
    assert len(browser.pending()) == 1
