"""
Email MCP server (Master Prompt §3, §5.1, Phase 8).

Real Gmail API (gmail.googleapis.com), never screen-scraping, per §0.3 and
§5.1's "not screen-scraping where an API exists". Same failure-mode
discipline as Phase 2's search server: missing/rejected credentials, a
network failure, a non-2xx response, and a malformed response body are
all distinct, raised, logged exceptions - never an empty/placeholder
result (§0.2).

Three actions, matching §5.1's "draft-then-confirm by default":
  - `draft`      - creates a real Gmail draft (message saved, nothing sent).
  - `send_draft` - sends a previously-created draft by id. This is the
                   action a confirmed `ConfirmationQueue` entry replays.
  - `send`       - sends directly, bypassing the draft step. Only ever
                   called by `CommunicationAgent` for a recipient that is
                   both already-known and on the user's auto-send
                   allowlist (§10.2 #3) - the server itself does not know
                   or enforce that policy, the agent does; the server's
                   only job is the mechanics plus the rate limit below.

Rate limiting (§10.2 #3) applies to `send_draft` and `send` only, never to
`draft` - drafting never puts a message on the wire, so it shouldn't
compete with the send budget.

Phase 23 (§25) adds two more actions, both read-only over inbox mail and
so neither touches the send-rate-limiter above:
  - `list_incoming` - fetches real inbox messages via the Gmail API
    (message list + per-message metadata GET, real API calls, never HTML
    scraping, per §0.3).
  - `triage`        - runs `list_incoming` through an optional injected
    `MLMRouter` (§4.1) for urgency scoring and spam classification, plus a
    local, dependency-free extractive summary. Per this phase's Definition
    of Done, a classification failure (model unavailable) never drops or
    silently mis-tags a message - the message is still returned, just with
    its label fields `None` and a `triage_error` describing what failed
    (§0.2, the same rule Phase 8's Slack `ok:false` test already applies
    to sends, now applied to triage reads).
"""
from __future__ import annotations

import base64
import logging
import os
from dataclasses import dataclass
from email.mime.text import MIMEText
from typing import Any, Protocol, cast

import httpx

from jarvis.rag.mlm.router import MLMRouter, MLMUnavailableAllTiersError
from jarvis.resilience.circuit_breaker import CircuitBreaker, call_with_retry
from jarvis.resilience.rate_limiter import RateLimiter

_URGENCY_LABELS = ["urgent", "normal", "low"]
_SPAM_LABELS = ["spam", "not_spam"]

logger = logging.getLogger("jarvis.mcp.servers.email")

_GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"


class EmailProviderError(Exception):
    """Base for all email-provider failures. Always carries a real cause."""


class EmailAuthError(EmailProviderError):
    """OAuth token missing or rejected (401/403) - never silently no-ops."""


class EmailUnavailableError(EmailProviderError):
    """Network failure, timeout, or non-2xx/malformed response."""


@dataclass
class EmailMessage:
    id: str
    thread_id: str
    sender: str
    subject: str
    snippet: str


class HttpTransport(Protocol):
    """Same injectable-transport seam as `search_server.HttpTransport`, so
    tests can force every failure mode without a real network call."""

    async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response: ...

    async def get(self, url: str, *, headers: dict[str, str], params: dict[str, Any]) -> httpx.Response: ...


class HttpxTransport:
    def __init__(self, timeout_s: float = 15.0):
        self._timeout_s = timeout_s

    async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.post(url, headers=headers, json=json)

    async def get(self, url: str, *, headers: dict[str, str], params: dict[str, Any]) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.get(url, headers=headers, params=params)


def _build_raw_message(to: str, subject: str, body: str) -> str:
    mime = MIMEText(body)
    mime["to"] = to
    mime["subject"] = subject
    return base64.urlsafe_b64encode(mime.as_bytes()).decode("ascii")


class GmailProvider:
    """
    Real Gmail API client. Requires JARVIS_GMAIL_OAUTH_TOKEN in the
    environment (a Bearer OAuth2 access token) - a missing token is a
    configuration error, raised immediately, not a fallback to some
    weaker/unauthenticated path (there isn't one for Gmail, and §0.3
    forbids inventing one via scraping).
    """

    def __init__(self, oauth_token: str | None = None, transport: HttpTransport | None = None):
        self._token = oauth_token if oauth_token is not None else os.environ.get("JARVIS_GMAIL_OAUTH_TOKEN")
        self._transport = transport or HttpxTransport()

    def _headers(self) -> dict[str, str]:
        if not self._token:
            raise EmailAuthError(
                "JARVIS_GMAIL_OAUTH_TOKEN is not set - refusing to send/draft without real auth (§0.3)"
            )
        return {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}

    async def _post(self, path: str, json_body: dict[str, Any]) -> dict[str, Any]:
        headers = self._headers()
        try:
            response = await self._transport.post(f"{_GMAIL_API_BASE}{path}", headers=headers, json=json_body)
        except httpx.HTTPError as exc:
            raise EmailUnavailableError(f"network error calling Gmail API: {exc}") from exc

        if response.status_code in (401, 403):
            raise EmailAuthError(f"Gmail API rejected credentials: HTTP {response.status_code}")
        if response.status_code not in (200, 201):
            raise EmailUnavailableError(
                f"Gmail API returned HTTP {response.status_code}: {response.text[:200]}"
            )
        try:
            return cast(dict[str, Any], response.json())
        except ValueError as exc:
            raise EmailUnavailableError(f"unexpected response body from Gmail API: {exc}") from exc

    async def create_draft(self, to: str, subject: str, body: str) -> str:
        raw = _build_raw_message(to, subject, body)
        data = await self._post("/drafts", {"message": {"raw": raw}})
        draft_id = data.get("id")
        if not draft_id:
            raise EmailUnavailableError(f"Gmail API draft response missing 'id': {data}")
        return cast(str, draft_id)

    async def send_draft(self, draft_id: str) -> str:
        data = await self._post("/drafts/send", {"id": draft_id})
        message_id = data.get("id")
        if not message_id:
            raise EmailUnavailableError(f"Gmail API send-draft response missing 'id': {data}")
        return cast(str, message_id)

    async def send_message(self, to: str, subject: str, body: str) -> str:
        raw = _build_raw_message(to, subject, body)
        data = await self._post("/messages/send", {"raw": raw})
        message_id = data.get("id")
        if not message_id:
            raise EmailUnavailableError(f"Gmail API send response missing 'id': {data}")
        return cast(str, message_id)

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        headers = self._headers()
        try:
            response = await self._transport.get(f"{_GMAIL_API_BASE}{path}", headers=headers, params=params)
        except httpx.HTTPError as exc:
            raise EmailUnavailableError(f"network error calling Gmail API: {exc}") from exc

        if response.status_code in (401, 403):
            raise EmailAuthError(f"Gmail API rejected credentials: HTTP {response.status_code}")
        if response.status_code != 200:
            raise EmailUnavailableError(
                f"Gmail API returned HTTP {response.status_code}: {response.text[:200]}"
            )
        try:
            return cast(dict[str, Any], response.json())
        except ValueError as exc:
            raise EmailUnavailableError(f"unexpected response body from Gmail API: {exc}") from exc

    async def list_incoming(self, max_results: int = 20) -> list[EmailMessage]:
        """Real two-step Gmail API fetch, same shape a real client uses:
        `messages.list` for ids, then `messages.get` (metadata-only, so no
        full body download) per id for subject/from/snippet. Never HTML
        scraping (§0.3)."""
        listing = await self._get(
            "/messages", {"maxResults": max_results, "labelIds": "INBOX"}
        )
        entries = listing.get("messages")
        if entries is None:
            # A genuinely empty inbox still returns {"messages": []} in the
            # real Gmail API - only a missing key is malformed.
            raise EmailUnavailableError(f"Gmail API list response missing 'messages': {listing}")

        messages: list[EmailMessage] = []
        for entry in entries:
            msg_id = entry.get("id")
            if not msg_id:
                raise EmailUnavailableError(f"Gmail API list entry missing 'id': {entry}")
            detail = await self._get(
                f"/messages/{msg_id}",
                {"format": "metadata", "metadataHeaders": "Subject,From"},
            )
            headers_list = detail.get("payload", {}).get("headers", [])
            header_map = {h.get("name"): h.get("value", "") for h in headers_list}
            messages.append(
                EmailMessage(
                    id=msg_id,
                    thread_id=detail.get("threadId", ""),
                    sender=header_map.get("From", ""),
                    subject=header_map.get("Subject", ""),
                    snippet=detail.get("snippet", ""),
                )
            )
        return messages


class EmailMCPServer:
    """MCP server wrapping a GmailProvider behind a circuit breaker + retry
    (draft/send independently, so a flaky send doesn't trip drafting and
    vice versa) plus a shared send-rate-limiter (§10.2 #3)."""

    domain = "email"

    def __init__(
        self,
        provider: GmailProvider,
        max_attempts: int = 3,
        max_sends_per_minute: int = 20,
        mlm_router: MLMRouter | None = None,
    ):
        self._provider = provider
        self._max_attempts = max_attempts
        self._draft_breaker = CircuitBreaker(name="gmail_draft", failure_threshold=3, reset_timeout_s=30.0)
        self._send_breaker = CircuitBreaker(name="gmail_send", failure_threshold=3, reset_timeout_s=30.0)
        self._list_breaker = CircuitBreaker(name="gmail_list", failure_threshold=3, reset_timeout_s=30.0)
        self._send_rate_limiter = RateLimiter(name="email_send", max_calls=max_sends_per_minute, window_s=60.0)
        # Phase 23 (§25): optional - a server with no router registered
        # simply can't triage (every triage call fails closed with a typed
        # error, see `_classify_one` below), but `list_incoming`/`draft`/
        # `send*` all keep working exactly as before either way (§0.11).
        self._mlm_router = mlm_router

    async def call(self, action: str, resource: str, agent_id: str = "", **kwargs: Any) -> Any:
        if action == "draft":
            subject = kwargs.get("subject", "")
            body = kwargs.get("body", "")

            async def attempt() -> str:
                return await self._provider.create_draft(resource, subject, body)

            draft_id = await call_with_retry(
                attempt, breaker=self._draft_breaker, max_attempts=self._max_attempts,
                retry_on=(EmailUnavailableError,),
            )
            logger.info("email draft created to=%s draft_id=%s", resource, draft_id)
            return {"draft_id": draft_id, "to": resource}

        if action == "send_draft":
            requested_draft_id = kwargs.get("draft_id")
            if not requested_draft_id:
                raise EmailProviderError("action 'send_draft' requires 'draft_id'")
            self._send_rate_limiter.check()

            async def attempt() -> str:
                return await self._provider.send_draft(requested_draft_id)

            message_id = await call_with_retry(
                attempt, breaker=self._send_breaker, max_attempts=self._max_attempts,
                retry_on=(EmailUnavailableError,),
            )
            logger.info(
                "email sent (from draft) to=%s draft_id=%s message_id=%s",
                resource, requested_draft_id, message_id,
            )
            return {"message_id": message_id, "to": resource, "draft_id": requested_draft_id}

        if action == "send":
            subject = kwargs.get("subject", "")
            body = kwargs.get("body", "")
            self._send_rate_limiter.check()

            async def attempt() -> str:
                return await self._provider.send_message(resource, subject, body)

            message_id = await call_with_retry(
                attempt, breaker=self._send_breaker, max_attempts=self._max_attempts,
                retry_on=(EmailUnavailableError,),
            )
            logger.info("email sent (direct) to=%s message_id=%s", resource, message_id)
            return {"message_id": message_id, "to": resource}

        if action == "list_incoming":
            max_results = kwargs.get("max_results", 20)

            async def attempt_list() -> list[EmailMessage]:
                return await self._provider.list_incoming(max_results)

            messages = await call_with_retry(
                attempt_list, breaker=self._list_breaker, max_attempts=self._max_attempts,
                retry_on=(EmailUnavailableError,),
            )
            logger.info("email list_incoming count=%d", len(messages))
            return [self._message_to_dict(m) for m in messages]

        if action == "triage":
            max_results = kwargs.get("max_results", 20)

            async def attempt_list() -> list[EmailMessage]:
                return await self._provider.list_incoming(max_results)

            messages = await call_with_retry(
                attempt_list, breaker=self._list_breaker, max_attempts=self._max_attempts,
                retry_on=(EmailUnavailableError,),
            )
            results = [await self._triage_one(m) for m in messages]
            logger.info(
                "email triage count=%d errors=%d",
                len(results), sum(1 for r in results if r.get("triage_error")),
            )
            return results

        raise EmailProviderError(
            f"unsupported email action '{action}' (known: draft, send_draft, send, list_incoming, triage)"
        )

    def _message_to_dict(self, message: EmailMessage) -> dict[str, Any]:
        return {
            "id": message.id,
            "thread_id": message.thread_id,
            "from": message.sender,
            "subject": message.subject,
            "snippet": message.snippet,
        }

    def _summarize(self, message: EmailMessage) -> str:
        """Local, dependency-free extractive summary - the subject plus
        the first sentence of the snippet, truncated. Never calls a model;
        this is text processing on data already fetched, not scraping
        (§0.3's rule is about *fetching*, not about summarizing what a
        real API already returned)."""
        text = message.snippet.strip()
        first_sentence = text.split(". ")[0][:160]
        if message.subject:
            return f"{message.subject}: {first_sentence}" if first_sentence else message.subject
        return first_sentence or "(no content)"

    async def _triage_one(self, message: EmailMessage) -> dict[str, Any]:
        """A classification failure never drops the message - it is
        always returned with its real subject/sender/snippet, only the
        label fields degrade to `None` plus a `triage_error` (§0.2, this
        phase's Definition of Done)."""
        base = self._message_to_dict(message)
        base["summary"] = self._summarize(message)
        base["urgency"] = None
        base["spam"] = None
        base["triage_error"] = None

        if self._mlm_router is None:
            base["triage_error"] = "no MLM router configured - message left unlabeled"
            return base

        classify_text = f"{message.subject}\n{message.snippet}"
        try:
            urgency_result = await self._mlm_router.classify(classify_text, _URGENCY_LABELS)
            spam_result = await self._mlm_router.classify(classify_text, _SPAM_LABELS)
        except MLMUnavailableAllTiersError as exc:
            base["triage_error"] = f"classification unavailable: {exc}"
            logger.warning("email triage classification failed id=%s error=%s", message.id, exc)
            return base

        base["urgency"] = urgency_result.label
        base["spam"] = spam_result.label == "spam"
        return base
