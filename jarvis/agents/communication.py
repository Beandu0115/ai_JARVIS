"""
Communication Agent (Master Prompt §5 table row 5, §5.1, Phase 8).

"Reads/drafts/sends email and messages, manages calendar" - calendar is
deliberately not wired in yet, same reasoning `research.py` used to defer
browser MCP until Phase 7: §13's own Phase 8 line names only "email/
messaging MCP servers", and there is no reason to declare a scope for a
server that doesn't exist yet (§3's "loud ToolExecutionError, not a
security hole" already covers that case if it's attempted early).

§5.1's two rules this agent exists to enforce:

  1. "Draft-then-confirm by default for anything that sends; a
     user-configurable allowlist governs what may auto-send." Implemented
     as: every send composes a real draft/pending record first, then
     either (a) sends immediately IF the recipient is both already-known
     (this agent has sent to them before, at least once via confirmation)
     AND on the caller-supplied allowlist, or (b) is submitted to the
     `ConfirmationQueue` (§14) and waits for a human to call
     `confirm_send`/`reject_send`.
  2. "New-recipient sends always require confirmation regardless of
     user-configured allowlists" - note the *and* above: allowlist
     membership alone is never sufficient, only allowlist-membership
     *plus* prior confirmed history. A recipient can be pre-listed in the
     allowlist and still get its first send routed through confirmation;
     it only becomes eligible for auto-send after that first confirmation
     succeeds and the recipient is recorded as known.

This agent has "the highest real-world blast radius after LAM" (§5.1) -
it never calls email/messaging providers directly; every send-type action
still passes through `self.gateway`, so the permission broker, the audit
log (§10.5, `gateway.call_log()`), and the MCP servers' own rate limiters
(§10.2 #3) all apply regardless of which path (auto-send vs. confirmed)
a given message took.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from jarvis.agents.base import Agent
from jarvis.security.confirmation_queue import ConfirmationQueue
from jarvis.security.permission_broker import Scope

logger = logging.getLogger("jarvis.agents.communication")


class UnknownPendingChannelError(Exception):
    """Raised if a pending action's channel isn't one this agent knows how
    to replay - should never happen unless the queue was tampered with
    outside this agent, but is a loud error rather than a silent no-op."""


@dataclass
class CommunicationAgent(Agent):
    confirmation_queue: ConfirmationQueue | None = None
    auto_send_allowlist: set[str] = field(default_factory=set)
    _known_recipients: set[str] = field(default_factory=set, repr=False)

    def __post_init__(self) -> None:
        if self.confirmation_queue is None:
            raise ValueError(
                "CommunicationAgent requires a confirmation_queue (§5.1, §14) - "
                "there is no 'send directly, confirm later' mode for this agent"
            )
        # No directory-style scoping for email/messaging (same reasoning
        # ResearchAgent uses for its search grant) - "*" is correct here.
        self.grant(Scope("email", "draft", "*"))
        self.grant(Scope("email", "send_draft", "*"))
        self.grant(Scope("email", "send", "*"))
        self.grant(Scope("messaging", "send", "*"))

    def _eligible_for_auto_send(self, recipient: str) -> bool:
        is_new = recipient not in self._known_recipients
        return (not is_new) and (recipient in self.auto_send_allowlist)

    # -- email (§5.1: Gmail API via Email MCP server) -----------------------

    async def compose_email(self, to: str, subject: str, body: str) -> dict[str, Any]:
        """Always drafts first (a real Gmail draft, nothing sent yet).
        Only sends immediately for an already-known, allowlisted
        recipient; otherwise queues a confirmation and returns its id."""
        draft = await self.gateway.call(
            self.agent_id, domain="email", action="draft", resource=to, subject=subject, body=body
        )

        if self._eligible_for_auto_send(to):
            result = await self.gateway.call(
                self.agent_id, domain="email", action="send_draft",
                resource=to, draft_id=draft["draft_id"],
            )
            logger.info("email auto-sent (known + allowlisted) to=%s", to)
            return {"status": "sent", **result}

        # __post_init__ raises if confirmation_queue is None, so this is
        # always safe - the assert just makes that guarantee visible to
        # the type checker at each call site (mypy can't see across methods).
        assert self.confirmation_queue is not None
        record = self.confirmation_queue.submit(
            agent_id=self.agent_id,
            channel="email",
            action="send_draft",
            summary=f"Email to {to}: {subject!r}",
            payload={"to": to, "draft_id": draft["draft_id"]},
        )
        logger.info(
            "email drafted, awaiting confirmation pending_id=%s to=%s", record.id, to
        )
        return {"status": "pending_confirmation", "pending_id": record.id, "draft_id": draft["draft_id"]}

    async def draft_reply(self, to: str, original_subject: str, body: str) -> dict[str, Any]:
        """Phase 23 (§25): reply-draft generation for email triage. Pure
        convenience wrapper - reuses `compose_email`'s existing
        draft-then-confirm path unchanged, no new send/confirm logic. A
        reply subject is prefixed with 'Re: ' only if it isn't already
        (mirrors any real mail client's own de-duplication)."""
        subject = original_subject if original_subject.lower().startswith("re:") else f"Re: {original_subject}"
        return await self.compose_email(to, subject, body)

    # -- messaging (§5.1: one MCP server per channel, Slack first) ----------

    async def send_message(self, channel_id: str, text: str) -> dict[str, Any]:
        """Slack has no server-side draft object (see `messaging_server.py`),
        so the 'draft' for messaging is purely this pending record - the
        text never reaches Slack until a human confirms (or the channel is
        already known + allowlisted)."""
        if self._eligible_for_auto_send(channel_id):
            result = await self.gateway.call(
                self.agent_id, domain="messaging", action="send", resource=channel_id, text=text
            )
            logger.info("message auto-sent (known + allowlisted) channel=%s", channel_id)
            return {"status": "sent", **result}

        assert self.confirmation_queue is not None
        record = self.confirmation_queue.submit(
            agent_id=self.agent_id,
            channel="messaging",
            action="send",
            summary=f"Message to {channel_id}: {text[:60]!r}",
            payload={"channel_id": channel_id, "text": text},
        )
        logger.info(
            "message queued, awaiting confirmation pending_id=%s channel=%s", record.id, channel_id
        )
        return {"status": "pending_confirmation", "pending_id": record.id}

    # -- confirm/reject (§14's confirm/reject surface, driven from here) ----

    async def confirm_send(self, pending_id: str) -> dict[str, Any]:
        """Approves the pending action and actually performs the send.
        Only after a real send succeeds does the recipient/channel become
        'known' - a rejected or failed send never grants future auto-send
        eligibility."""
        assert self.confirmation_queue is not None
        record = self.confirmation_queue.approve(pending_id)

        if record.channel == "email":
            result = await self.gateway.call(
                self.agent_id, domain="email", action="send_draft",
                resource=record.payload["to"], draft_id=record.payload["draft_id"],
            )
            self._known_recipients.add(record.payload["to"])
            logger.info("confirmed email send pending_id=%s to=%s", pending_id, record.payload["to"])
            return {"status": "sent", **result}

        if record.channel == "messaging":
            result = await self.gateway.call(
                self.agent_id, domain="messaging", action="send",
                resource=record.payload["channel_id"], text=record.payload["text"],
            )
            self._known_recipients.add(record.payload["channel_id"])
            logger.info(
                "confirmed message send pending_id=%s channel=%s", pending_id, record.payload["channel_id"]
            )
            return {"status": "sent", **result}

        raise UnknownPendingChannelError(f"pending action has unknown channel '{record.channel}'")

    def reject_send(self, pending_id: str, note: str | None = None) -> None:
        assert self.confirmation_queue is not None
        self.confirmation_queue.reject(pending_id, note=note)
        logger.info("rejected pending send pending_id=%s note=%r", pending_id, note)

    def known_recipients(self) -> set[str]:
        return set(self._known_recipients)
