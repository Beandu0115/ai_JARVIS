"""
Messaging MCP server (Master Prompt §3, §5.1, Phase 8).

§5.1: "Other channels (Slack, SMS, Telegram, Discord) each get their own
MCP server behind a common tool schema." Slack goes first here, via the
real Slack Web API (`chat.postMessage`) - same §0.3 rule as email/search:
a real API with a key/token, never a bridge that scrapes a client. Adding
Telegram/Discord/SMS later is "one more MCP server" behind the same
`domain = "messaging"` / `send` action shape, per §3's whole point -
exactly the extension story `research.py` already used for why the
browser MCP server was deferred rather than half-built.

One honest asymmetry versus `email_server.py`: Slack has no server-side
"draft" object the way Gmail does, so there is no `draft` action here.
The draft-then-confirm gate for messaging lives entirely in
`ConfirmationQueue` (§5.1, §14) - the composed text sits pending there,
never touching Slack's API, until a human approves it and
`CommunicationAgent` calls `send` for the first time.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Protocol, cast

import httpx

from jarvis.resilience.circuit_breaker import CircuitBreaker, call_with_retry
from jarvis.resilience.rate_limiter import RateLimiter

logger = logging.getLogger("jarvis.mcp.servers.messaging")

_SLACK_POST_MESSAGE_URL = "https://slack.com/api/chat.postMessage"


class MessagingProviderError(Exception):
    """Base for all messaging-provider failures. Always carries a real cause."""


class MessagingAuthError(MessagingProviderError):
    """Bot token missing or rejected - never silently no-ops."""


class MessagingUnavailableError(MessagingProviderError):
    """Network failure, timeout, non-2xx response, or a Slack-level
    `"ok": false` error payload (Slack returns HTTP 200 for API-level
    errors too - a 200 with `ok: false` must not be mistaken for success,
    the exact silent-empty-result shape §0.2 warns about)."""


class HttpTransport(Protocol):
    async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response: ...


class HttpxTransport:
    def __init__(self, timeout_s: float = 10.0):
        self._timeout_s = timeout_s

    async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.post(url, headers=headers, json=json)


class SlackProvider:
    """
    Real Slack Web API client. Requires JARVIS_SLACK_BOT_TOKEN in the
    environment - a missing token is a configuration error, raised
    immediately rather than silently degrading to some other channel.
    """

    def __init__(self, bot_token: str | None = None, transport: HttpTransport | None = None):
        self._token = bot_token if bot_token is not None else os.environ.get("JARVIS_SLACK_BOT_TOKEN")
        self._transport = transport or HttpxTransport()

    async def send_message(self, channel: str, text: str) -> str:
        if not self._token:
            raise MessagingAuthError(
                "JARVIS_SLACK_BOT_TOKEN is not set - refusing to send without real auth (§0.3)"
            )

        headers = {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}
        try:
            response = await self._transport.post(
                _SLACK_POST_MESSAGE_URL, headers=headers, json={"channel": channel, "text": text}
            )
        except httpx.HTTPError as exc:
            raise MessagingUnavailableError(f"network error calling Slack API: {exc}") from exc

        if response.status_code in (401, 403):
            raise MessagingAuthError(f"Slack API rejected credentials: HTTP {response.status_code}")
        if response.status_code != 200:
            raise MessagingUnavailableError(
                f"Slack API returned HTTP {response.status_code}: {response.text[:200]}"
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise MessagingUnavailableError(f"unexpected response body from Slack API: {exc}") from exc

        if not data.get("ok"):
            error = data.get("error", "unknown_error")
            if error in ("invalid_auth", "not_authed", "account_inactive", "token_revoked"):
                raise MessagingAuthError(f"Slack API rejected credentials: {error}")
            raise MessagingUnavailableError(f"Slack API returned ok=false: {error}")

        ts = data.get("ts")
        if not ts:
            raise MessagingUnavailableError(f"Slack API ok=true response missing 'ts': {data}")
        return cast(str, ts)


class MessagingMCPServer:
    """MCP server wrapping a SlackProvider behind a circuit breaker + retry
    plus a shared send-rate-limiter (§10.2 #3), same shape as
    `EmailMCPServer`'s send path."""

    domain = "messaging"

    def __init__(
        self,
        provider: SlackProvider,
        max_attempts: int = 3,
        max_sends_per_minute: int = 20,
    ):
        self._provider = provider
        self._max_attempts = max_attempts
        self._breaker = CircuitBreaker(name="slack_send", failure_threshold=3, reset_timeout_s=30.0)
        self._send_rate_limiter = RateLimiter(name="messaging_send", max_calls=max_sends_per_minute, window_s=60.0)

    async def call(self, action: str, resource: str, agent_id: str = "", **kwargs: Any) -> Any:
        if action != "send":
            raise MessagingProviderError(f"unsupported messaging action '{action}' (only 'send' is supported)")

        text = kwargs.get("text", "")
        if not text:
            raise MessagingProviderError("action 'send' requires non-empty 'text'")

        self._send_rate_limiter.check()

        async def attempt() -> str:
            return await self._provider.send_message(resource, text)

        ts = await call_with_retry(
            attempt, breaker=self._breaker, max_attempts=self._max_attempts,
            retry_on=(MessagingUnavailableError,),
        )
        logger.info("message sent channel=%s ts=%s", resource, ts)
        return {"ts": ts, "channel": resource}
