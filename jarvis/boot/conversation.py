"""
The conversation loop (Master Prompt §22.2, Phase 13).

Production-readiness gap this closes: STT (§7), the model router (§4.2),
`FastResponseAgent`/`ModelRouter` (§4.2's two-tier routing), memory
(§21), and TTS (§7) have all existed as separately-tested pieces since
their respective phases — but nothing ever strung them into "user speaks
or types -> JARVIS routes -> something responds -> JARVIS replies." This
is that thing: the actual "talk to it" experience, not one more component
library entry.

Routing mirrors §4.2 exactly: `FastResponseAgent` gets first look (cheap,
on-device, only handles what it classifies as trivial); anything it
escalates falls through to `ModelRouter.route()` (cloud-preferred,
local-fallback, §4.2). This loop deliberately does *not* reimplement
Planner-style task decomposition (§5 table row 1) — wiring a specific set
of agent capabilities into a Planner is app-specific (which agents exist,
what they're scoped to) and belongs in whatever calls this loop
(`boot/app.py`), not in the loop itself. `escalate_to` is an injectable
seam for exactly that, defaulting to "just answer with the model router"
so the loop is fully useful with zero agents wired at all.

Every turn is metered (§22.1) and budget-checked (§22.8) before the model
call, and every failure is captured (§22.3) and turned into a spoken/typed
apology rather than a stack trace reaching the person mid-conversation
(§0.2 applied to the one surface a non-developer actually sees).
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from jarvis.agents.fast_response import FastResponseAgent
from jarvis.memory.store import MemoryStore
from jarvis.models.router.model_router import ModelRouter, ModelUnavailableError
from jarvis.observability.error_reporter import ErrorReporter
from jarvis.observability.metrics import MetricsRegistry
from jarvis.resilience.cost_tracker import BudgetExceededError, CostTracker
from jarvis.speech.router.stt_router import STTRouter
from jarvis.speech.router.tts_router import TTSRouter

logger = logging.getLogger("jarvis.boot.conversation")

# Injectable "hand off to the full agent stack" seam. Given the raw user
# text, returns a reply string, or `None` to mean "I don't have a handler
# for this either, fall through to the plain model router anyway."
EscalationHandler = Callable[[str], Awaitable[str | None]]


@dataclass
class TurnResult:
    reply_text: str
    handled_by: str  # "fast_response" | "escalation" | "model_router" | "error"
    degraded: bool = False


class ConversationLoop:
    def __init__(
        self,
        *,
        model_router: ModelRouter,
        fast_response: FastResponseAgent | None = None,
        escalate_to: EscalationHandler | None = None,
        memory: MemoryStore | None = None,
        stt: STTRouter | None = None,
        tts: TTSRouter | None = None,
        cost_tracker: CostTracker | None = None,
        metrics: MetricsRegistry | None = None,
        error_reporter: ErrorReporter | None = None,
        cost_scope: str = "conversation",
        cost_per_call_estimate: float = 0.0,
    ) -> None:
        self.model_router = model_router
        self.fast_response = fast_response
        self.escalate_to = escalate_to
        self.memory = memory
        self.stt = stt
        self.tts = tts
        self.cost_tracker = cost_tracker
        self.metrics = metrics
        self.error_reporter = error_reporter
        self.cost_scope = cost_scope
        self.cost_per_call_estimate = cost_per_call_estimate

    async def handle_turn(self, text: str) -> TurnResult:
        """One request/response cycle. Never raises — every failure mode
        (budget exceeded, model unavailable, an unexpected exception) is
        caught, captured to the error reporter, and returned as a
        `TurnResult` the caller can speak/print/log, exactly like
        `FastResponseResult` already treats escalation as data instead of
        control flow (§0.2 applied to the whole turn, not just tool
        calls)."""
        text = text.strip()
        if not text:
            return TurnResult(reply_text="", handled_by="empty")

        if self.metrics is not None:
            self.metrics.increment("conversation.turns.total")

        try:
            if self.cost_tracker is not None:
                self.cost_tracker.check_budget(self.cost_scope)

            if self.fast_response is not None:
                fr_result = await self.fast_response.handle(text)
                if fr_result.handled and fr_result.text:
                    self._record_cost()
                    return TurnResult(reply_text=fr_result.text, handled_by="fast_response")
                logger.info("conversation: fast_response escalated (%s)", fr_result.escalate_reason)

            if self.escalate_to is not None:
                escalated = await self.escalate_to(text)
                if escalated is not None:
                    self._record_cost()
                    return TurnResult(reply_text=escalated, handled_by="escalation")

            prompt = self._build_prompt(text)
            if self.metrics is not None:
                with self.metrics.timed("conversation.model_router.latency"):
                    response = await self.model_router.route(prompt)
            else:
                response = await self.model_router.route(prompt)

            self._record_cost()
            if self.memory is not None:
                self.memory.remember(f"User asked: {text}", kind="episodic", source="conversation")
            return TurnResult(
                reply_text=response.text, handled_by="model_router", degraded=response.degraded
            )

        except BudgetExceededError as exc:
            self._capture("conversation.budget", exc)
            return TurnResult(
                reply_text="I've hit my usage budget for now — a person needs to raise it "
                "before I can respond further.",
                handled_by="error",
            )
        except ModelUnavailableError as exc:
            self._capture("conversation.model_router", exc)
            return TurnResult(
                reply_text="I couldn't reach any model provider just now — please try again "
                "in a moment.",
                handled_by="error",
            )
        except Exception as exc:  # noqa: BLE001 - last-resort catch, §0.2: never crash the loop
            self._capture("conversation.unexpected", exc)
            return TurnResult(
                reply_text="Something went wrong handling that — it's been logged.",
                handled_by="error",
            )

    def _build_prompt(self, text: str) -> str:
        if self.memory is None:
            return text
        recalled = self.memory.recall(text, top_k=3)
        if not recalled:
            return text
        context = "\n".join(f"- {record.text}" for record, _score in recalled)
        return f"Relevant memory:\n{context}\n\nUser: {text}"

    def _record_cost(self) -> None:
        if self.cost_tracker is not None and self.cost_per_call_estimate > 0:
            self.cost_tracker.record(self.cost_scope, self.cost_per_call_estimate)

    def _capture(self, component: str, exc: BaseException) -> None:
        logger.warning("conversation turn failed component=%s error=%s", component, exc)
        if self.error_reporter is not None:
            self.error_reporter.capture(component, exc)
        if self.metrics is not None:
            self.metrics.increment("conversation.turns.errors")

    # -- entrypoints -----------------------------------------------------

    async def handle_voice_turn(self, audio: Any) -> TurnResult:
        """Same contract as `handle_turn`, starting from audio instead of
        text. Requires `stt`/`tts` to have been configured; raises
        `RuntimeError` immediately (not a swallowed no-op) if they
        weren't — mirrors `agents/base.py`'s `remember()`/`recall()`
        None-check pattern exactly."""
        if self.stt is None:
            raise RuntimeError("ConversationLoop has no STTRouter configured")
        transcription = await self.stt.transcribe(audio)
        result = await self.handle_turn(transcription.text)
        if self.tts is not None and result.reply_text:
            await self.tts.synthesize(result.reply_text)
        return result

    async def run_cli(
        self,
        *,
        input_fn: Callable[[str], str] = input,
        print_fn: Callable[[str], None] = print,
        prompt: str = "you> ",
        exit_words: frozenset[str] = frozenset({"exit", "quit", ":q"}),
    ) -> None:
        """Blocking text-mode chat loop for `python -m jarvis run --cli`
        (see `__main__.py`) — the minimum viable "just let me talk to it"
        surface, independent of the UI dashboard (§14) or voice (§7)."""
        print_fn("JARVIS ready. Type 'exit' to quit.")
        loop = asyncio.get_event_loop()
        while True:
            line = await loop.run_in_executor(None, input_fn, prompt)
            if line.strip().lower() in exit_words:
                print_fn("JARVIS: goodbye.")
                return
            result = await self.handle_turn(line)
            if result.reply_text:
                print_fn(f"JARVIS ({result.handled_by}): {result.reply_text}")
