"""
Kill switch (Master Prompt §10.2, §13 Phase 7).

§10.2 #2 requires input injection (keystrokes/clicks) to carry "a hard
kill-switch" - something that immediately and unconditionally stops an
agent's ability to act on input hardware, independent of whatever scope
the permission broker (§10.1) already granted. This is deliberately a
*separate* primitive from `PermissionBroker`: a grant answers "was this
agent ever allowed to do this kind of thing", the kill switch answers "is
input control allowed to happen *right now*, full stop" - tripping it
must not require revoking every individual grant one at a time, and must
take effect on the very next call, not the next session.

Trip is never automatic-reset (§0.2 in spirit: a kill switch that silently
re-arms itself is functionally the same as one that never worked). Only an
explicit `reset()` clears it.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable

logger = logging.getLogger("jarvis.security.kill_switch")


@dataclass
class KillSwitchEvent:
    tripped: bool
    timestamp: float
    reason: str | None = None


class KillSwitch:
    """Global (per input-control-center) switch. Anything gating a
    real-world-effecting action (input injection today; extendable to other
    §10.2 high-risk actions later) should check `is_tripped()` at the point
    of execution, not just at grant time - defense in depth alongside the
    permission broker, not a replacement for it."""

    def __init__(self) -> None:
        self._tripped: bool = False
        self._history: list[KillSwitchEvent] = []
        self._on_trip: list[Callable[[str], None]] = []

    def on_trip(self, callback: Callable[[str], None]) -> None:
        """Register a callback invoked synchronously when the switch trips,
        e.g. so the input-control indicator (§14) and any active session
        registry can react on the same call, not on a best-effort poll."""
        self._on_trip.append(callback)

    def trip(self, reason: str = "manual") -> None:
        self._tripped = True
        self._history.append(KillSwitchEvent(tripped=True, timestamp=time.time(), reason=reason))
        logger.warning("kill switch TRIPPED reason=%s", reason)
        for callback in self._on_trip:
            try:
                callback(reason)
            except Exception:
                # A misbehaving observer must never prevent the trip itself
                # from taking effect (§0.2 - the switch tripping is the one
                # thing here that is not allowed to fail silently OR loudly
                # fail to happen because of an unrelated bug).
                logger.exception("kill switch on_trip callback raised")

    def reset(self, reason: str = "manual") -> None:
        self._tripped = False
        self._history.append(KillSwitchEvent(tripped=False, timestamp=time.time(), reason=reason))
        logger.info("kill switch reset reason=%s", reason)

    def is_tripped(self) -> bool:
        return self._tripped

    def history(self) -> list[KillSwitchEvent]:
        return list(self._history)


class KillSwitchEngaged(Exception):
    """Raised at the point of execution when an action is blocked because
    the kill switch is tripped - distinct from `PermissionDenied` (never
    had the scope) and `SandboxViolationError`-style errors (had the scope
    but broke a static rule), so callers/tests can tell "stopped by the
    kill switch" apart from "was never allowed"."""
