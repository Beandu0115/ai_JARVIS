"""
SLM router (Master Prompt §4.1 row 5, §4.2's "cheap on-device classifier").

Two distinct jobs, both device-local, neither ever touches the network:

  1. `is_trivial(text)` - the §4.2 "cheap on-device classifier [that]
     decides trivial-vs-not." This is what `FastResponseAgent`
     (jarvis/agents/fast_response.py) calls *before* deciding whether to
     handle a request itself or escalate it to the full Planner/agent
     stack. The classifier is an injectable `TriviaClassifier` seam - the
     shipped `HeuristicTriviaClassifier` is a deliberately simple
     word-count + escalation-keyword placeholder, same "real thing now,
     swap in something smarter later" pattern as every other placeholder
     backend in this codebase - not a trained model.

  2. `respond(text, provider=...)` - once something *is* judged trivial,
     actually generate the reply via a registered `SLMProvider`. There is
     no cloud/local split to route between here (see base.py's docstring
     for why): this only chooses between local providers, defaulting to
     whichever was registered `is_default=True` (or the first one
     registered, if none was marked default). A caller can still name a
     specific provider explicitly, same "explicit intent is never
     silently overridden" rule as every other router in this codebase.

A provider failure always raises a typed error - never an empty/placeholder
reply (§0.2). It is the *caller's* job (FastResponseAgent) to decide that
"SLM failed" means "escalate to the full agent stack", not this router's.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from jarvis.models.slm.base import SLMProvider, SLMResponse
from jarvis.resilience.circuit_breaker import CircuitBreaker, CircuitOpenError, call_with_retry

logger = logging.getLogger("jarvis.models.slm.router")

_WORD_RE = re.compile(r"\S+")

DEFAULT_ESCALATION_KEYWORDS: frozenset[str] = frozenset(
    {
        "write", "code", "debug", "refactor", "build", "research", "search",
        "email", "send", "message", "schedule", "calendar", "analyze",
        "analyse", "plan", "draft", "summarize", "summarise", "browse",
        "click", "open", "install", "deploy", "run", "execute", "file",
        "delete", "why", "how", "explain",
    }
)


class TriviaClassifier(Protocol):
    def is_trivial(self, text: str) -> bool: ...


@dataclass
class HeuristicTriviaClassifier:
    """
    Placeholder classifier (see module docstring). A request is trivial
    only if it's short *and* contains none of the escalation keywords -
    both conditions matter, since a short request like "delete my files"
    is exactly the kind of thing that must never be silently handled by
    a tool-less, unaudited, no-MCP-scope agent (§10.1: no agent gets
    implicit capability it wasn't granted, and the Fast-Response Agent is
    granted none at all).
    """

    max_words: int = 12
    escalation_keywords: frozenset[str] = field(default_factory=lambda: DEFAULT_ESCALATION_KEYWORDS)

    def is_trivial(self, text: str) -> bool:
        words = _WORD_RE.findall(text)
        if not words or len(words) > self.max_words:
            return False
        lowered = text.lower()
        if any(keyword in lowered for keyword in self.escalation_keywords):
            return False
        return True


class SLMProviderNotFoundError(Exception):
    """Raised when an explicitly-requested SLM provider name isn't registered at all."""


class SLMNoProviderRegisteredError(Exception):
    """Raised when no provider is registered at all and none was requested by name."""


class SLMUnavailableError(Exception):
    """Raised when a registered provider (explicit or default) fails."""


@dataclass
class SLMProviderStatus:
    name: str
    tier: str
    healthy: bool
    is_default: bool


class SLMRouter:
    def __init__(self, default: str | None = None, classifier: TriviaClassifier | None = None, max_attempts: int = 2):
        self._providers: dict[str, SLMProvider] = {}
        self._breakers: dict[str, CircuitBreaker] = {}
        self._default = default
        self._classifier = classifier or HeuristicTriviaClassifier()
        self._max_attempts = max_attempts

    def register(self, provider: SLMProvider, *, is_default: bool = False) -> None:
        self._providers[provider.name] = provider
        self._breakers[provider.name] = CircuitBreaker(
            name=f"slm:{provider.name}", failure_threshold=3, reset_timeout_s=30.0
        )
        if is_default or self._default is None:
            self._default = provider.name
        logger.info("slm_provider registered name=%s default=%s", provider.name, provider.name == self._default)

    def list_providers(self) -> list[SLMProviderStatus]:
        return [
            SLMProviderStatus(
                name=name,
                tier=provider.tier,
                healthy=self._breakers[name].state.value != "open",
                is_default=(name == self._default),
            )
            for name, provider in self._providers.items()
        ]

    def is_trivial(self, text: str) -> bool:
        return self._classifier.is_trivial(text)

    async def respond(self, text: str, provider: str | None = None, **kwargs: Any) -> SLMResponse:
        name = provider or self._default
        if name is None:
            raise SLMNoProviderRegisteredError("no SLM provider registered")
        if name not in self._providers:
            raise SLMProviderNotFoundError(
                f"'{name}' is not a registered SLM provider. Available: {list(self._providers)}"
            )

        slm_provider = self._providers[name]
        breaker = self._breakers[name]
        try:
            response = await call_with_retry(
                lambda: slm_provider.respond(text, **kwargs),
                breaker=breaker,
                max_attempts=self._max_attempts,
            )
        except CircuitOpenError as exc:
            raise SLMUnavailableError(f"'{name}' is currently unavailable (circuit open): {exc}") from exc
        except Exception as exc:
            raise SLMUnavailableError(f"SLM provider '{name}' failed: {exc}") from exc

        logger.info("slm responded provider=%s", name)
        return response
