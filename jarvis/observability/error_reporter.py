"""
Crash/error visibility for a non-developer (Master Prompt §22.3, Phase 13).

Production-readiness gap this closes: "right now a failure surfaces as a
Python exception in a log file." `ErrorReporter` is the one place every
top-level failure funnels through (the app's own top-level `try/except`
in `boot/app.py`, plus anywhere else that would otherwise only log and
move on) so the dashboard (§14) can show a real person a short, honest
"this failed, here's why, here's when" instead of nothing.

Deliberately not a telemetry/crash-reporting *service* — no network call,
no opt-in/opt-out flag to design, no PII policy to write (§0.9: that is a
real future trigger, not a day-one need for a single-user local app). This
is just a bounded in-memory ring buffer plus the existing `logging` call
that already happened — it never replaces logging, only adds a
UI-readable surface on top of it.
"""
from __future__ import annotations

import logging
import time
import traceback
from dataclasses import dataclass

logger = logging.getLogger("jarvis.observability.errors")


@dataclass
class ErrorEvent:
    timestamp: float
    component: str
    message: str
    traceback_text: str


class ErrorReporter:
    """Bounded ring buffer of recent errors. `capture()` never raises —
    a broken error reporter must never be the thing that takes down the
    process it's supposed to be reporting on (§0.2's spirit applied to
    the reporter itself)."""

    def __init__(self, *, max_events: int = 50) -> None:
        self._events: list[ErrorEvent] = []
        self._max_events = max_events

    def capture(self, component: str, exc: BaseException) -> ErrorEvent:
        event = ErrorEvent(
            timestamp=time.time(),
            component=component,
            message=str(exc) or type(exc).__name__,
            traceback_text="".join(
                traceback.format_exception(type(exc), exc, exc.__traceback__)
            ),
        )
        try:
            self._events.append(event)
            if len(self._events) > self._max_events:
                del self._events[: len(self._events) - self._max_events]
        except Exception:
            # Recording bookkeeping must never mask the original error.
            logger.exception("ErrorReporter failed to record an event")
        logger.error("captured error component=%s message=%s", component, event.message)
        return event

    def latest(self) -> ErrorEvent | None:
        return self._events[-1] if self._events else None

    def recent(self, limit: int = 10) -> list[ErrorEvent]:
        return list(reversed(self._events[-limit:]))

    def clear(self) -> None:
        self._events.clear()

    def __len__(self) -> int:
        return len(self._events)
