"""
Input-control indicator (Master Prompt §10.2, §14, §13 Phase 7).

§10.2 #2 requires input injection to be "visibly indicated to the user
(e.g., a persistent on-screen indicator when an agent has input control)".
§14's own trigger table names this exact need and is explicit that Phase 7
"cannot honestly reach its stated Definition of Done without *some* answer"
to it, and that if §14 is still undesigned when this phase starts, this
phase must "resolve at least that much of it" rather than stub the
indicator out as a bare in-memory boolean.

This resolves the minimum slice: a real *rendered* surface (a small,
dependency-free HTML file, `render()`-ed to disk on every state change)
that a future UI (§14.3's still-open "primary surface" question) can point
a window/webview/iframe at today, plus the in-memory status other code
checks. It is intentionally not a claim that this *is* the final §14 UI -
§13 Phase 11 still owns designing that properly - only that "an agent has
input control" is never true without something a human can actually see
change on screen, per this phase's Definition of Done.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from html import escape
from pathlib import Path

logger = logging.getLogger("jarvis.security.input_indicator")

_DEFAULT_RENDER_PATH = Path.home() / ".jarvis" / "input_control_indicator.html"


@dataclass
class IndicatorState:
    active: bool
    agent_id: str | None
    session_id: str | None
    since: float | None


class InputControlIndicator:
    """Tracks whether *any* agent currently holds input control and renders
    that as a real file on every change (never batched/delayed - §0.2
    applies to visibility guarantees too: a stale indicator is as
    dangerous as a silently-failed tool call)."""

    def __init__(self, render_path: str | Path | None = None):
        self._render_path = Path(render_path) if render_path else _DEFAULT_RENDER_PATH
        self._state = IndicatorState(active=False, agent_id=None, session_id=None, since=None)
        self.render()

    @property
    def render_path(self) -> Path:
        return self._render_path

    def activate(self, agent_id: str, session_id: str) -> None:
        self._state = IndicatorState(
            active=True, agent_id=agent_id, session_id=session_id, since=time.time()
        )
        logger.info("input indicator ON agent=%s session=%s", agent_id, session_id)
        self.render()

    def deactivate(self, reason: str = "released") -> None:
        was_active = self._state.active
        self._state = IndicatorState(active=False, agent_id=None, session_id=None, since=None)
        if was_active:
            logger.info("input indicator OFF reason=%s", reason)
        self.render()

    def snapshot(self) -> IndicatorState:
        return self._state

    def is_active(self) -> bool:
        return self._state.active

    def render(self) -> Path:
        """Writes the current state to a real HTML file - the §14 'rendered
        surface'. Kept deliberately tiny/dependency-free (no template
        engine) so this never becomes a second thing that can fail
        silently; a write failure here raises rather than being swallowed,
        since a caller relying on the indicator existing must know if it
        didn't get written."""
        self._render_path.parent.mkdir(parents=True, exist_ok=True)
        if self._state.active:
            body = (
                f'<div class="jarvis-input-indicator active">'
                f'\u26a0 INPUT CONTROL ACTIVE — agent "{escape(self._state.agent_id or "")}" '
                f'(session {escape(self._state.session_id or "")})'
                f"</div>"
            )
        else:
            body = '<div class="jarvis-input-indicator idle">Input control idle</div>'
        html = (
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<style>.jarvis-input-indicator{font-family:sans-serif;padding:8px 14px;"
            "border-radius:6px}.active{background:#c0392b;color:#fff}"
            ".idle{background:#2c2c2c;color:#888}</style></head><body>"
            f"{body}</body></html>"
        )
        self._render_path.write_text(html, encoding="utf-8")
        return self._render_path
