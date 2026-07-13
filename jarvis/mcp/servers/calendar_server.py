"""
Calendar MCP server (Master Prompt §4.1, §21, Phase 14).

Deliberately deferred at §4.1 ("build when a real need for calendar
actions surfaces") until Phase 14's Documents/Notes/Tasks feature work
gave it a real, stated trigger. Built on the real Google Calendar API
(`www.googleapis.com/calendar/v3`), never a scraped ICS feed or a fake
in-memory calendar - same rule §0.3 already applies to search and email.

Same failure-mode discipline as the search (Phase 2) and email (Phase 8)
servers: missing/rejected credentials, a network failure, a non-2xx
response, and a malformed response body are all distinct, raised, logged
exceptions - never an empty/placeholder result (§0.2). `list_events`
returning an empty list for a genuinely event-free window is a legitimate
result (mirrors the SAM-router "empty is a real answer" distinction,
§4.1's own table) - it is never returned because of an unhandled
exception; that path raises instead.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Protocol, cast

import httpx

from jarvis.resilience.circuit_breaker import CircuitBreaker, call_with_retry

logger = logging.getLogger("jarvis.mcp.servers.calendar")

_CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3/calendars/primary/events"


class CalendarProviderError(Exception):
    """Base for all calendar-provider failures. Always carries a real cause."""


class CalendarAuthError(CalendarProviderError):
    """OAuth token missing or rejected (401/403) - never silently no-ops."""


class CalendarUnavailableError(CalendarProviderError):
    """Network failure, timeout, or non-2xx/malformed response."""


@dataclass
class CalendarEvent:
    id: str
    summary: str
    start: str
    end: str


class HttpTransport(Protocol):
    """Same injectable-transport seam as `search_server.HttpTransport` /
    `email_server.HttpTransport`, so tests can force every failure mode
    without a real network call."""

    async def get(self, url: str, *, headers: dict[str, str], params: dict[str, Any]) -> httpx.Response: ...
    async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response: ...
    async def delete(self, url: str, *, headers: dict[str, str]) -> httpx.Response: ...


class HttpxTransport:
    def __init__(self, timeout_s: float = 15.0):
        self._timeout_s = timeout_s

    async def get(self, url: str, *, headers: dict[str, str], params: dict[str, Any]) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.get(url, headers=headers, params=params)

    async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.post(url, headers=headers, json=json)

    async def delete(self, url: str, *, headers: dict[str, str]) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.delete(url, headers=headers)


class GoogleCalendarProvider:
    """Real Google Calendar API client. Requires
    `JARVIS_CALENDAR_OAUTH_TOKEN` in the environment (a Bearer OAuth2
    access token) - a missing token is a configuration error, raised
    immediately, never a fallback to a weaker/unauthenticated path (§0.3
    forbids inventing one via scraping)."""

    def __init__(self, oauth_token: str | None = None, transport: HttpTransport | None = None):
        self._token = (
            oauth_token if oauth_token is not None else os.environ.get("JARVIS_CALENDAR_OAUTH_TOKEN")
        )
        self._transport = transport or HttpxTransport()

    def _headers(self) -> dict[str, str]:
        if not self._token:
            raise CalendarAuthError(
                "JARVIS_CALENDAR_OAUTH_TOKEN is not set - refusing to touch the calendar without real auth (§0.3)"
            )
        return {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}

    def _handle_response(self, response: httpx.Response) -> dict[str, Any]:
        if response.status_code in (401, 403):
            raise CalendarAuthError(f"Google Calendar API rejected credentials: HTTP {response.status_code}")
        if response.status_code not in (200, 201):
            raise CalendarUnavailableError(
                f"Google Calendar API returned HTTP {response.status_code}: {response.text[:200]}"
            )
        try:
            return cast(dict[str, Any], response.json())
        except ValueError as exc:
            raise CalendarUnavailableError(f"unexpected response body from Google Calendar API: {exc}") from exc

    async def create_event(self, summary: str, start: str, end: str) -> CalendarEvent:
        headers = self._headers()
        body = {"summary": summary, "start": {"dateTime": start}, "end": {"dateTime": end}}
        try:
            response = await self._transport.post(_CALENDAR_API_BASE, headers=headers, json=body)
        except httpx.HTTPError as exc:
            raise CalendarUnavailableError(f"network error calling Google Calendar API: {exc}") from exc
        data = self._handle_response(response)
        event_id = data.get("id")
        if not event_id:
            raise CalendarUnavailableError(f"Google Calendar API create response missing 'id': {data}")
        return CalendarEvent(id=event_id, summary=summary, start=start, end=end)

    async def list_events(self, time_min: str | None = None, time_max: str | None = None) -> list[CalendarEvent]:
        headers = self._headers()
        params: dict[str, Any] = {"singleEvents": "true", "orderBy": "startTime"}
        if time_min:
            params["timeMin"] = time_min
        if time_max:
            params["timeMax"] = time_max
        try:
            response = await self._transport.get(_CALENDAR_API_BASE, headers=headers, params=params)
        except httpx.HTTPError as exc:
            raise CalendarUnavailableError(f"network error calling Google Calendar API: {exc}") from exc
        data = self._handle_response(response)
        items = data.get("items")
        if items is None:
            raise CalendarUnavailableError(f"Google Calendar API list response missing 'items': {data}")
        events = []
        for item in items:
            start = item.get("start", {}).get("dateTime", item.get("start", {}).get("date", ""))
            end = item.get("end", {}).get("dateTime", item.get("end", {}).get("date", ""))
            events.append(CalendarEvent(id=item.get("id", ""), summary=item.get("summary", ""), start=start, end=end))
        return events

    async def delete_event(self, event_id: str) -> None:
        headers = self._headers()
        try:
            response = await self._transport.delete(f"{_CALENDAR_API_BASE}/{event_id}", headers=headers)
        except httpx.HTTPError as exc:
            raise CalendarUnavailableError(f"network error calling Google Calendar API: {exc}") from exc
        if response.status_code in (401, 403):
            raise CalendarAuthError(f"Google Calendar API rejected credentials: HTTP {response.status_code}")
        if response.status_code not in (200, 204):
            raise CalendarUnavailableError(
                f"Google Calendar API delete returned HTTP {response.status_code}: {response.text[:200]}"
            )


class CalendarMCPServer:
    """MCP server wrapping a `GoogleCalendarProvider` behind a circuit
    breaker + retry, same pattern as `EmailMCPServer`."""

    domain = "calendar"

    def __init__(self, provider: GoogleCalendarProvider, max_attempts: int = 3):
        self._provider = provider
        self._max_attempts = max_attempts
        self._breaker = CircuitBreaker(name="google_calendar", failure_threshold=3, reset_timeout_s=30.0)

    async def call(self, action: str, resource: str, agent_id: str = "", **kwargs: Any) -> Any:
        if action == "create_event":
            start = kwargs.get("start")
            end = kwargs.get("end")
            if not start or not end:
                raise CalendarProviderError("action 'create_event' requires 'start' and 'end'")

            async def attempt() -> CalendarEvent:
                return await self._provider.create_event(resource, start, end)

            event = await call_with_retry(
                attempt, breaker=self._breaker, max_attempts=self._max_attempts,
                retry_on=(CalendarUnavailableError,),
            )
            logger.info("calendar event created id=%s summary=%s", event.id, event.summary)
            return {"id": event.id, "summary": event.summary, "start": event.start, "end": event.end}

        if action == "list_events":
            async def attempt_list() -> list[CalendarEvent]:
                return await self._provider.list_events(kwargs.get("time_min"), kwargs.get("time_max"))

            events = await call_with_retry(
                attempt_list, breaker=self._breaker, max_attempts=self._max_attempts,
                retry_on=(CalendarUnavailableError,),
            )
            logger.info("calendar list_events count=%d", len(events))
            return [{"id": e.id, "summary": e.summary, "start": e.start, "end": e.end} for e in events]

        if action == "delete_event":
            async def attempt_delete() -> None:
                await self._provider.delete_event(resource)

            await call_with_retry(
                attempt_delete, breaker=self._breaker, max_attempts=self._max_attempts,
                retry_on=(CalendarUnavailableError,),
            )
            logger.info("calendar event deleted id=%s", resource)
            return {"deleted": resource}

        raise CalendarProviderError(f"unsupported calendar action '{action}' (known: create_event, list_events, delete_event)")
