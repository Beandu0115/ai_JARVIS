"""
Input control center (Master Prompt §10.2 #2, Phase 7).

§10.2 requires input injection to require "an explicit per-session grant",
be "visibly indicated" (`InputControlIndicator`), and have "a hard
kill-switch" (`KillSwitch`). Those three primitives are each their own
small, independently-testable module (§0.4); this file is the thing that
actually wires them together into "is this specific input action allowed
*right now*", so that logic lives in exactly one place rather than being
re-derived at every call site.

Note this is a second, narrower gate than the permission broker (§10.1):
the broker answers "was this agent ever granted `automation:input:*`
at all" (checked once, up front, by the MCP gateway before this class is
even reached); this class answers "did that agent's *specific session*
explicitly acquire input control, and is the kill switch clear" - a scope
grant alone is never sufficient to move a mouse (§10.2's "explicit
per-session grant" is additional to, not a substitute for, §10.1's scope
check).
"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass

from jarvis.security.input_indicator import InputControlIndicator
from jarvis.security.kill_switch import KillSwitch, KillSwitchEngaged

logger = logging.getLogger("jarvis.lam.input_control")


class NoActiveInputSessionError(Exception):
    """Raised when an input action is attempted without first acquiring a
    session for that resource - distinct from PermissionDenied (which
    means the agent was never even granted the scope) and from
    KillSwitchEngaged (which means it was granted and acquired, but
    stopped anyway)."""


@dataclass
class InputSession:
    session_id: str
    agent_id: str
    resource: str
    token: str
    acquired_at: float


class InputControlCenter:
    """One instance is shared by every session an `AutomationMCPServer`
    handles. Sessions are keyed by `resource` (the same scope string the
    permission broker checked), one active session per resource at a
    time."""

    def __init__(self, indicator: InputControlIndicator, kill_switch: KillSwitch):
        self._indicator = indicator
        self._kill_switch = kill_switch
        self._sessions: dict[str, InputSession] = {}
        # A kill-switch trip must clear every active session immediately,
        # not just block new ones (§10.2 - "a hard kill-switch" would be a
        # lie if a session acquired before the trip kept working after it).
        self._kill_switch.on_trip(self._on_kill_switch_trip)

    @property
    def indicator(self) -> InputControlIndicator:
        return self._indicator

    @property
    def kill_switch(self) -> KillSwitch:
        return self._kill_switch

    def _on_kill_switch_trip(self, reason: str) -> None:
        cleared = list(self._sessions.keys())
        self._sessions.clear()
        self._indicator.deactivate(reason=f"kill-switch:{reason}")
        if cleared:
            logger.warning("kill switch cleared active input sessions=%s", cleared)

    def acquire(self, agent_id: str, resource: str) -> InputSession:
        if self._kill_switch.is_tripped():
            raise KillSwitchEngaged(
                "kill switch is tripped - reset() it before acquiring input control"
            )
        session = InputSession(
            session_id=resource,
            agent_id=agent_id,
            resource=resource,
            token=uuid.uuid4().hex,
            acquired_at=time.time(),
        )
        self._sessions[resource] = session
        self._indicator.activate(agent_id=agent_id, session_id=resource)
        logger.info("input control acquired agent=%s resource=%s", agent_id, resource)
        return session

    def release(self, resource: str, reason: str = "released") -> None:
        if self._sessions.pop(resource, None) is not None:
            logger.info("input control released resource=%s reason=%s", resource, reason)
        if not self._sessions:
            self._indicator.deactivate(reason=reason)

    def ensure_active(self, agent_id: str, resource: str) -> InputSession:
        """Call this immediately before every single input action - not
        just at acquire time - so a kill-switch trip mid-session is caught
        on the very next call (§10.2), not only the next acquire()."""
        if self._kill_switch.is_tripped():
            raise KillSwitchEngaged("kill switch is tripped - action refused")
        session = self._sessions.get(resource)
        if session is None or session.agent_id != agent_id:
            raise NoActiveInputSessionError(
                f"agent '{agent_id}' has no active input session for resource '{resource}' "
                "- call input.acquire first"
            )
        return session

    def is_active(self, resource: str) -> bool:
        return resource in self._sessions
