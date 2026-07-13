"""
Confirmation queue (Master Prompt §5.1, §14, §13 Phase 8).

§5.1 requires "draft-then-confirm by default for anything that sends" from
the Communication Agent. §14.2's second row names the exact gap this
closes: "a confirm/reject surface for Communication Agent drafts", first
forced by Phase 8, and §13's own Phase 8 trigger check is explicit that
this is "no longer optional and must be resolved before this phase's
Definition of Done is met, not deferred again."

Same shape as Phase 7's `InputControlIndicator`: an in-memory record of
what's pending, plus a real *rendered* file (`render()`, dependency-free
HTML, re-written on every state change) that a future UI (§14.3's still-
open "primary surface" question, §13 Phase 11) can point a window/webview
at today. This is not a claim that it's the final §14 UI - only that a
Communication Agent draft is never "confirmed" by an in-memory API call
alone; there is always something a human could actually look at.

Approve/reject are terminal - a resolved action cannot be resolved again
(§0.2 in spirit: silently re-approving an already-sent action is exactly
the kind of state confusion that must be a loud error, not a no-op).
"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.security.confirmation_queue")

_DEFAULT_RENDER_PATH = Path.home() / ".jarvis" / "pending_confirmations.html"


class ConfirmationNotFoundError(Exception):
    """Raised when approve()/reject() is given an unknown pending_id -
    never silently a no-op (§0.2)."""


class ConfirmationAlreadyResolvedError(Exception):
    """Raised when approve()/reject() targets an action that was already
    approved or rejected - resolution is terminal, never re-appliable."""


@dataclass
class PendingAction:
    id: str
    agent_id: str
    channel: str  # "email" | "messaging" | future channels
    action: str  # the MCP action that will actually run on approval, e.g. "send_draft"
    summary: str  # one-line human-readable preview - what a person sees before approving
    payload: dict[str, Any]  # everything needed to replay the action on approval
    created_at: float
    status: str = "pending"  # pending | approved | rejected
    resolved_at: float | None = None
    resolution_note: str | None = None


class ConfirmationQueue:
    """Holds every send-type action awaiting human approval, across every
    channel the Communication Agent uses. One queue, not one per channel -
    a human reviewing pending sends should see everything in one place,
    not have to check email's queue and messaging's queue separately."""

    def __init__(self, render_path: str | Path | None = None):
        self._render_path = Path(render_path) if render_path else _DEFAULT_RENDER_PATH
        self._pending: dict[str, PendingAction] = {}
        self.render()

    @property
    def render_path(self) -> Path:
        return self._render_path

    def submit(
        self,
        *,
        agent_id: str,
        channel: str,
        action: str,
        summary: str,
        payload: dict[str, Any],
    ) -> PendingAction:
        record = PendingAction(
            id=str(uuid.uuid4()),
            agent_id=agent_id,
            channel=channel,
            action=action,
            summary=summary,
            payload=payload,
            created_at=time.time(),
        )
        self._pending[record.id] = record
        logger.info(
            "confirmation queued id=%s agent=%s channel=%s summary=%r",
            record.id, agent_id, channel, summary,
        )
        self.render()
        return record

    def get(self, pending_id: str) -> PendingAction:
        try:
            return self._pending[pending_id]
        except KeyError:
            raise ConfirmationNotFoundError(pending_id) from None

    def list_pending(self) -> list[PendingAction]:
        return [p for p in self._pending.values() if p.status == "pending"]

    def list_all(self) -> list[PendingAction]:
        return list(self._pending.values())

    def approve(self, pending_id: str) -> PendingAction:
        record = self.get(pending_id)
        if record.status != "pending":
            raise ConfirmationAlreadyResolvedError(
                f"pending action '{pending_id}' already resolved as '{record.status}'"
            )
        record.status = "approved"
        record.resolved_at = time.time()
        logger.info("confirmation approved id=%s channel=%s", pending_id, record.channel)
        self.render()
        return record

    def reject(self, pending_id: str, note: str | None = None) -> PendingAction:
        record = self.get(pending_id)
        if record.status != "pending":
            raise ConfirmationAlreadyResolvedError(
                f"pending action '{pending_id}' already resolved as '{record.status}'"
            )
        record.status = "rejected"
        record.resolved_at = time.time()
        record.resolution_note = note
        logger.info("confirmation rejected id=%s channel=%s note=%r", pending_id, record.channel, note)
        self.render()
        return record

    def render(self) -> Path:
        """Writes every still-pending action to a real HTML file - the §14
        'confirm/reject surface'. Kept dependency-free like the input
        indicator; a write failure raises rather than being swallowed.

        `summary` (built from an email subject/body or message text) and
        `channel` can contain arbitrary attacker/agent-influenced text, so
        every field is HTML-escaped before it goes into this file - the
        same rule `ui/dashboard.py` already applies to its own render of
        this same queue. Never interpolate untrusted text into HTML
        unescaped, even into a file nothing currently serves over HTTP."""
        self._render_path.parent.mkdir(parents=True, exist_ok=True)
        pending = self.list_pending()
        if pending:
            rows = "".join(
                f'<li class="pending-item"><strong>{escape(p.channel)}</strong>: '
                f'{escape(p.summary)} <code>{escape(p.id)}</code></li>'
                for p in pending
            )
            body = f'<ul class="pending-list">{rows}</ul>'
        else:
            body = '<p class="no-pending">No actions awaiting confirmation.</p>'
        html = (
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<style>body{font-family:sans-serif}.pending-list{list-style:none;padding:0}"
            ".pending-item{background:#fff3cd;border:1px solid #e0c36a;padding:8px 12px;"
            "margin:6px 0;border-radius:6px}.no-pending{color:#888}</style></head><body>"
            f"<h3>Pending confirmations</h3>{body}</body></html>"
        )
        self._render_path.write_text(html, encoding="utf-8")
        return self._render_path
