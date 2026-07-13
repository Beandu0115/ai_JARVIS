import asyncio

import pytest

from jarvis.boot.bootstrap import ServiceRegistry, ServiceStatus
from jarvis.config.settings import Config
from jarvis.kernel.event_bus.event_bus import Event, EventBus


def test_config_defaults_present():
    config = Config.load()
    assert config.get("app.name") == "jarvis-ai-os"
    assert config.get("logging.level") == "INFO"


def test_config_dot_get_missing_returns_default():
    config = Config.load()
    assert config.get("nonexistent.key", "fallback") == "fallback"


def test_config_env_override(monkeypatch):
    monkeypatch.setenv("JARVIS_APP_ENV", "production")
    config = Config.load()
    assert config.get("app.env") == "production"


@pytest.mark.asyncio
async def test_eventbus_publish_and_receive():
    bus = EventBus()
    received = []

    async def handler(event: Event):
        received.append(event)

    bus.subscribe("test.event", handler)
    await bus.start()
    await bus.publish(Event(type="test.event", payload={"x": 1}))
    await asyncio.sleep(0.05)
    await bus.stop()

    assert len(received) == 1
    assert received[0].payload == {"x": 1}


@pytest.mark.asyncio
async def test_eventbus_handler_exception_does_not_crash_bus():
    bus = EventBus()
    calls = []

    def bad_handler(event: Event):
        raise RuntimeError("boom")

    def good_handler(event: Event):
        calls.append(event)

    bus.subscribe("test.event", bad_handler)
    bus.subscribe("test.event", good_handler)
    await bus.start()
    await bus.publish(Event(type="test.event"))
    await asyncio.sleep(0.05)
    await bus.stop()

    assert len(calls) == 1  # good_handler still ran despite bad_handler raising


@pytest.mark.asyncio
async def test_eventbus_double_start_is_idempotent():
    bus = EventBus()
    await bus.start()
    await bus.start()
    await bus.stop()


@pytest.mark.asyncio
async def test_service_registry_starts_and_reports_running():
    registry = ServiceRegistry()

    async def forever():
        await asyncio.sleep(10)

    registry.register("worker", forever)
    await registry.start("worker")
    await asyncio.sleep(0.05)
    assert registry.get_status("worker") == ServiceStatus.RUNNING
    await registry.stop_all()


@pytest.mark.asyncio
async def test_service_registry_recovers_from_crash():
    registry = ServiceRegistry()
    attempts = {"count": 0}

    async def flaky():
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise RuntimeError("simulated crash")
        await asyncio.sleep(10)

    registry.register("flaky", flaky, max_restarts=5)
    await registry.start("flaky")
    await asyncio.sleep(2.5)  # allow a couple of backoff cycles (0.5s + 1.0s + margin)
    assert attempts["count"] >= 3
    assert registry.get_status("flaky") == ServiceStatus.RUNNING
    await registry.stop_all()
