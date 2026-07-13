"""
Local SLM provider (Master Prompt §4.1) - the only tier this model class
has (see base.py's module docstring for why there's no cloud half here).

`LocalSLMProvider` wraps a pluggable `SLMBackend`. The backend shipped here
(`TemplateSLMBackend`) is intentionally minimal - NOT a real small local
language model. Wiring an actual one (a quantized Phi/Qwen/Gemma variant
run on-device) is later work; what matters for Phase 9 is the *shape*:
the Fast-Response Agent (agents/fast_response.py) needs something real and
"always-warm" (zero network dependency, zero cold-start) to call today,
same reasoning as `TemplateLocalBackend` for the LLM class (Phase 3).
"""
from __future__ import annotations

from typing import Any, Protocol

from jarvis.models.slm.base import SLMResponse


class SLMBackend(Protocol):
    async def complete(self, text: str, **kwargs: Any) -> str: ...


class TemplateSLMBackend:
    """
    Deterministic, zero-dependency placeholder backend covering a small,
    fixed set of genuinely "trivial" commands (greetings, time-of-day
    style small talk, simple acknowledgements). Anything outside that set
    still gets a real (if generic) response rather than an empty one -
    `SLMRouter.is_trivial` (router.py) is what decides whether a request
    should even reach this backend at all; this backend's own job is just
    "never return nothing" for whatever it is asked.
    """

    _CANNED: dict[str, str] = {
        "hello": "Hello! How can I help?",
        "hi": "Hi there!",
        "thanks": "You're welcome.",
        "thank you": "You're welcome.",
        "ok": "Got it.",
        "okay": "Got it.",
    }

    async def complete(self, text: str, **kwargs: Any) -> str:
        key = text.strip().lower().rstrip("!.?")
        if key in self._CANNED:
            return self._CANNED[key]
        return f"[fast-response] acknowledged: {text.strip()[:120]}"


class LocalSLMProvider:
    tier = "local"

    def __init__(self, name: str = "local-slm-default", backend: SLMBackend | None = None):
        self.name = name
        self._backend = backend or TemplateSLMBackend()

    async def respond(self, text: str, **kwargs: Any) -> SLMResponse:
        reply = await self._backend.complete(text, **kwargs)
        if not reply:
            # Same §0.2 rule as every other provider in this codebase: a
            # real call that comes back empty is a failure, not a quiet
            # success dressed up as one.
            raise SLMUnavailableError(f"'{self.name}' produced an empty response")
        return SLMResponse(text=reply, model_name=self.name, tier="local")


class SLMUnavailableError(Exception):
    """Raised when a registered SLM backend fails or returns nothing."""
