"""
Circuit breaker + retry-with-backoff (Master Prompt §11.3).

Every external API call (search, email, LLM providers, ...) should be
wrapped in this so one flaky external API doesn't cascade into blocking
the whole agent layer. On breaker trip, the caller gets a clearly-typed
CircuitOpenError - never a hang, never a silent empty result (§0.2).
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Awaitable, Callable, TypeVar

logger = logging.getLogger("jarvis.resilience.circuit_breaker")

T = TypeVar("T")


class CircuitState(str, Enum):
    CLOSED = "closed"  # normal operation
    OPEN = "open"  # failing - reject calls immediately
    HALF_OPEN = "half_open"  # probing - allow one call through


class CircuitOpenError(Exception):
    """Raised when the breaker is open and a call is rejected without being attempted."""


@dataclass
class CircuitBreaker:
    name: str
    failure_threshold: int = 3
    reset_timeout_s: float = 30.0
    state: CircuitState = field(default=CircuitState.CLOSED)
    _consecutive_failures: int = field(default=0, repr=False)
    _opened_at: float | None = field(default=None, repr=False)

    def _maybe_half_open(self) -> None:
        if (
            self.state == CircuitState.OPEN
            and self._opened_at is not None
            and time.time() - self._opened_at >= self.reset_timeout_s
        ):
            self.state = CircuitState.HALF_OPEN
            logger.info("circuit_breaker half_open name=%s", self.name)

    def record_success(self) -> None:
        self._consecutive_failures = 0
        if self.state != CircuitState.CLOSED:
            logger.info("circuit_breaker closed name=%s", self.name)
        self.state = CircuitState.CLOSED
        self._opened_at = None

    def record_failure(self) -> None:
        self._consecutive_failures += 1
        if self._consecutive_failures >= self.failure_threshold:
            self.state = CircuitState.OPEN
            self._opened_at = time.time()
            logger.warning(
                "circuit_breaker opened name=%s consecutive_failures=%d",
                self.name,
                self._consecutive_failures,
            )

    def before_call(self) -> None:
        self._maybe_half_open()
        if self.state == CircuitState.OPEN:
            raise CircuitOpenError(
                f"circuit '{self.name}' is open ({self._consecutive_failures} consecutive failures)"
            )


async def call_with_retry(
    fn: Callable[[], Awaitable[T]],
    *,
    breaker: CircuitBreaker,
    max_attempts: int = 3,
    base_delay_s: float = 0.5,
    retry_on: tuple[type[Exception], ...] = (Exception,),
) -> T:
    """
    Runs `fn` behind `breaker` with exponential backoff.

    Raises the last real exception (or CircuitOpenError) rather than ever
    returning a placeholder/empty value - callers must see failures.
    """
    breaker.before_call()

    last_exc: Exception | None = None
    delay = base_delay_s
    for attempt in range(1, max_attempts + 1):
        try:
            result = await fn()
            breaker.record_success()
            return result
        except retry_on as exc:
            last_exc = exc
            breaker.record_failure()
            logger.warning(
                "call_with_retry failed name=%s attempt=%d/%d error=%s",
                breaker.name,
                attempt,
                max_attempts,
                exc,
            )
            if attempt < max_attempts:
                await asyncio.sleep(delay)
                delay *= 2

    assert last_exc is not None
    raise last_exc
