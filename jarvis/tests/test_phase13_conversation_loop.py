"""
Phase 13 (Master Prompt §22.2) - `ConversationLoop` tests. Uses fakes for
`ModelRouter`/`FastResponseAgent` rather than real providers, matching
this codebase's own convention (see `test_phase9_agents.py`) of testing
orchestration logic independent of any live network call.
"""
from __future__ import annotations

from dataclasses import dataclass

import pytest

from jarvis.boot.conversation import ConversationLoop
from jarvis.observability.error_reporter import ErrorReporter
from jarvis.observability.metrics import MetricsRegistry
from jarvis.resilience.cost_tracker import CostTracker


@dataclass
class _FakeModelResponse:
    text: str
    degraded: bool = False


class _FakeModelRouter:
    def __init__(self, reply: str = "a model reply", raise_exc: Exception | None = None):
        self.reply = reply
        self.raise_exc = raise_exc
        self.calls: list[str] = []

    async def route(self, prompt: str, **kwargs):
        self.calls.append(prompt)
        if self.raise_exc:
            raise self.raise_exc
        return _FakeModelResponse(text=self.reply)


@dataclass
class _FakeFastResult:
    handled: bool
    text: str | None = None
    escalate_reason: str | None = None


class _FakeFastResponse:
    def __init__(self, handled: bool, text: str = ""):
        self._handled = handled
        self._text = text

    async def handle(self, text: str) -> _FakeFastResult:
        if self._handled:
            return _FakeFastResult(handled=True, text=self._text)
        return _FakeFastResult(handled=False, escalate_reason="not trivial")


@pytest.mark.asyncio
async def test_empty_input_returns_empty_reply_without_calling_model():
    router = _FakeModelRouter()
    loop = ConversationLoop(model_router=router)
    result = await loop.handle_turn("   ")
    assert result.reply_text == ""
    assert router.calls == []


@pytest.mark.asyncio
async def test_fast_response_short_circuits_model_router():
    router = _FakeModelRouter()
    fast = _FakeFastResponse(handled=True, text="quick answer")
    loop = ConversationLoop(model_router=router, fast_response=fast)
    result = await loop.handle_turn("what time is it")
    assert result.handled_by == "fast_response"
    assert result.reply_text == "quick answer"
    assert router.calls == []


@pytest.mark.asyncio
async def test_fast_response_escalation_falls_through_to_model_router():
    router = _FakeModelRouter(reply="thoughtful answer")
    fast = _FakeFastResponse(handled=False)
    loop = ConversationLoop(model_router=router, fast_response=fast)
    result = await loop.handle_turn("write me a poem")
    assert result.handled_by == "model_router"
    assert result.reply_text == "thoughtful answer"
    assert len(router.calls) == 1


@pytest.mark.asyncio
async def test_custom_escalation_handler_is_tried_before_model_router():
    router = _FakeModelRouter()

    async def escalate(text: str) -> str | None:
        return f"agent handled: {text}"

    loop = ConversationLoop(model_router=router, escalate_to=escalate)
    result = await loop.handle_turn("do a task")
    assert result.handled_by == "escalation"
    assert "agent handled" in result.reply_text
    assert router.calls == []


@pytest.mark.asyncio
async def test_escalation_returning_none_falls_through_to_model_router():
    router = _FakeModelRouter(reply="fallback reply")

    async def escalate(text: str) -> str | None:
        return None

    loop = ConversationLoop(model_router=router, escalate_to=escalate)
    result = await loop.handle_turn("hello")
    assert result.handled_by == "model_router"
    assert result.reply_text == "fallback reply"


@pytest.mark.asyncio
async def test_budget_exceeded_returns_friendly_error_not_a_crash():
    router = _FakeModelRouter()
    tracker = CostTracker()
    tracker.set_budget("conversation", 0.0)
    tracker.record("conversation", 0.01)  # already over budget

    reporter = ErrorReporter()
    loop = ConversationLoop(model_router=router, cost_tracker=tracker, error_reporter=reporter)
    result = await loop.handle_turn("hello")

    assert result.handled_by == "error"
    assert "budget" in result.reply_text.lower()
    assert reporter.latest() is not None


@pytest.mark.asyncio
async def test_unexpected_exception_is_captured_and_not_raised():
    router = _FakeModelRouter(raise_exc=RuntimeError("provider exploded"))
    reporter = ErrorReporter()
    loop = ConversationLoop(model_router=router, error_reporter=reporter)
    result = await loop.handle_turn("hello")

    assert result.handled_by == "error"
    assert reporter.latest() is not None
    assert "provider exploded" in reporter.latest().message  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_successful_turn_records_metrics():
    router = _FakeModelRouter(reply="hi")
    metrics = MetricsRegistry()
    loop = ConversationLoop(model_router=router, metrics=metrics)
    await loop.handle_turn("hello")
    assert metrics.counter("conversation.turns.total") == 1
    assert metrics.timer("conversation.model_router.latency") is not None


@pytest.mark.asyncio
async def test_error_turn_records_error_metric():
    router = _FakeModelRouter(raise_exc=RuntimeError("boom"))
    metrics = MetricsRegistry()
    loop = ConversationLoop(model_router=router, metrics=metrics)
    await loop.handle_turn("hello")
    assert metrics.counter("conversation.turns.errors") == 1


@pytest.mark.asyncio
async def test_voice_turn_without_stt_configured_raises_loudly():
    router = _FakeModelRouter()
    loop = ConversationLoop(model_router=router)
    with pytest.raises(RuntimeError):
        await loop.handle_voice_turn(b"fake-audio-bytes")


@pytest.mark.asyncio
async def test_run_cli_exits_on_exit_word():
    router = _FakeModelRouter(reply="hi")
    loop = ConversationLoop(model_router=router)

    inputs = iter(["hello", "exit"])
    printed: list[str] = []

    await loop.run_cli(input_fn=lambda _prompt: next(inputs), print_fn=printed.append)

    assert any("goodbye" in line.lower() for line in printed)
    assert any("hi" in line for line in printed)
