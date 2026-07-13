"""
`NotificationRouter` (Master Prompt Phase 24, §25).

Pluggable notification channels - self-hosted push, in-dashboard browser
notifications, and email (reusing Phase 8's `EmailMCPServer` via the MCP
gateway rather than a second SMTP client, per §0.12's "reuse what's
already bulletproof" rule). A channel's job is only *delivery mechanics*;
whether a given notification is worth sending at all is `TaskScheduler`'s
decision, not this module's.

Fan-out never lets one channel's failure block the others (§0.2, the same
isolate-and-report-per-item shape already used by this phase's own
`EmailMCPServer.triage` for per-message classification failures) - every
channel gets a typed `NotificationResult`, success or failure, and a
channel that isn't configured/reachable never silently drops the
notification for the channels that *are* working.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Protocol

logger = logging.getLogger("jarvis.notifications.router")


class NotificationChannel(Protocol):
    name: str

    async def send(self, subject: str, message: str) -> dict[str, Any]: ...


@dataclass
class NotificationResult:
    channel: str
    ok: bool
    detail: dict[str, Any] | None = None
    error: str | None = None


@dataclass
class BrowserNotification:
    subject: str
    message: str
    created_at: float


class BrowserChannel:
    """In-memory queue a dashboard can poll (§11) - no external transport,
    so this channel can never itself fail on network grounds; it can only
    fail if appending to the queue raises, which is surfaced like every
    other channel's failure rather than assumed infallible."""

    name = "browser"

    def __init__(self) -> None:
        self._queue: list[BrowserNotification] = []

    async def send(self, subject: str, message: str) -> dict[str, Any]:
        note = BrowserNotification(subject=subject, message=message, created_at=time.time())
        self._queue.append(note)
        return {"queued": True, "count": len(self._queue)}

    def pending(self) -> list[BrowserNotification]:
        return list(self._queue)

    def clear(self) -> None:
        self._queue.clear()


class PushTransport(Protocol):
    async def post(self, url: str, *, json: dict[str, Any]) -> Any: ...


class PushChannel:
    """Self-hosted push (e.g. ntfy/Gotify-style HTTP push) - a real API
    call through an injectable transport, never a fabricated/scraped
    notification path (§0.3), same seam shape as every other HTTP-backed
    provider in this codebase."""

    name = "push"

    def __init__(self, url: str, transport: PushTransport):
        self._url = url
        self._transport = transport

    async def send(self, subject: str, message: str) -> dict[str, Any]:
        response = await self._transport.post(self._url, json={"title": subject, "message": message})
        return {"delivered": True, "response": response}


class EmailMCPGateway(Protocol):
    """Structural type matching `MCPGateway.call` - kept minimal so this
    module never imports the gateway/agent layers directly (§0.12's
    'reuse what's already bulletproof', one-way dependency)."""

    async def call(self, agent_id: str, domain: str, action: str, resource: str = "*", **kwargs: Any) -> Any: ...


class EmailChannel:
    """Reuses `EmailMCPServer` (Phase 8) for the email channel - real
    Gmail API send, no second SMTP client. Sends directly (not
    draft-then-confirm): a scheduled *notification* about a task, sent to
    the task owner, is not the same class of action §5.1's
    draft-then-confirm rule targets (a message to a third party); it
    carries no more real-world risk than the browser/push channels."""

    name = "email"

    def __init__(self, gateway: EmailMCPGateway, to_address: str, agent_id: str = "system.scheduler"):
        self._gateway = gateway
        self._to_address = to_address
        self._agent_id = agent_id

    async def send(self, subject: str, message: str) -> dict[str, Any]:
        return await self._gateway.call(
            self._agent_id, domain="email", action="send", resource=self._to_address,
            subject=subject, body=message,
        )


class NotificationRouter:
    def __init__(self) -> None:
        self._channels: dict[str, NotificationChannel] = {}

    def register(self, channel: NotificationChannel) -> None:
        self._channels[channel.name] = channel
        logger.info("notification channel registered name=%s", channel.name)

    def registered_channels(self) -> list[str]:
        return list(self._channels)

    async def notify(
        self, subject: str, message: str, channels: list[str] | None = None
    ) -> list[NotificationResult]:
        targets = channels if channels is not None else list(self._channels)
        results: list[NotificationResult] = []
        for name in targets:
            channel = self._channels.get(name)
            if channel is None:
                results.append(NotificationResult(channel=name, ok=False, error=f"unregistered channel '{name}'"))
                logger.warning("notification target unregistered name=%s", name)
                continue
            try:
                detail = await channel.send(subject, message)
                results.append(NotificationResult(channel=name, ok=True, detail=detail))
            except Exception as exc:
                # One channel's failure never blocks the others (§0.2) -
                # logged loudly here, and returned as a typed per-channel
                # result rather than raised, so callers see every outcome.
                logger.warning("notification channel failed name=%s error=%s", name, exc)
                results.append(NotificationResult(channel=name, ok=False, error=str(exc)))
        return results
