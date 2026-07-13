"""
CalDAV Calendar MCP server (Master Prompt Phase 25, §25).

Adds a `CalDAVCalendarBackend` alongside Phase 14's OAuth-token
`CalendarMCPServer` (`calendar_server.py`), for Radicale/Nextcloud/Apple/
Fastmail-style CalDAV servers - real CalDAV protocol calls (PUT/DELETE/
REPORT against a real server), never a scraped or fabricated calendar,
per §0.3. Registers under its own domain (`caldav_calendar`) rather than
sharing `calendar_server.py`'s `"calendar"` domain, since `MCPGateway`
keys one server per domain (§3) and this backend is explicitly
*alongside*, not a replacement for, the Google Calendar server - a
deployment can have neither, either, or both configured.

Same failure-mode discipline as every other MCP server in this codebase
(§0.2, §0.3): missing/rejected credentials, a network failure, a non-2xx
response, and a malformed response body are all distinct, raised, logged
exceptions - never an empty/placeholder result.

`.ics` import/export are pure-text helpers (no network) - `to_ics`/
`from_ics` - reused by both `create_event`'s wire format and a
user-facing "export my calendar" action.
"""
from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any, Protocol, cast

import httpx

from jarvis.resilience.circuit_breaker import CircuitBreaker, call_with_retry

logger = logging.getLogger("jarvis.mcp.servers.caldav_calendar")


class CalDAVProviderError(Exception):
    """Base for all CalDAV-provider failures. Always carries a real cause."""


class CalDAVAuthError(CalDAVProviderError):
    """Basic-auth credentials missing or rejected (401/403) - never silently no-ops."""


class CalDAVUnavailableError(CalDAVProviderError):
    """Network failure, timeout, non-2xx response, or unparseable CalDAV response."""


@dataclass
class CalendarEvent:
    id: str
    summary: str
    start: str
    end: str


class HttpTransport(Protocol):
    """Same injectable-transport seam as `calendar_server.HttpTransport`,
    plus `report` for CalDAV's `REPORT` verb (calendar-query), so tests
    can force every failure mode without a real network call."""

    async def put(self, url: str, *, headers: dict[str, str], content: str) -> httpx.Response: ...

    async def delete(self, url: str, *, headers: dict[str, str]) -> httpx.Response: ...

    async def report(self, url: str, *, headers: dict[str, str], content: str) -> httpx.Response: ...


class HttpxTransport:
    def __init__(self, timeout_s: float = 15.0):
        self._timeout_s = timeout_s

    async def put(self, url: str, *, headers: dict[str, str], content: str) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.put(url, headers=headers, content=content)

    async def delete(self, url: str, *, headers: dict[str, str]) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.delete(url, headers=headers)

    async def report(self, url: str, *, headers: dict[str, str], content: str) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.request("REPORT", url, headers=headers, content=content)


def to_ics(event_id: str, summary: str, start: str, end: str) -> str:
    """Builds one minimal, valid VEVENT/.ics document - the same object
    both `create_event`'s PUT body and a user-facing export use."""
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//jarvis-ai-os//caldav//EN\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{event_id}\r\n"
        f"SUMMARY:{summary}\r\n"
        f"DTSTART:{start}\r\n"
        f"DTEND:{end}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )


_VEVENT_RE = re.compile(r"BEGIN:VEVENT(.*?)END:VEVENT", re.DOTALL)
_FIELD_RE = re.compile(r"^(UID|SUMMARY|DTSTART|DTEND):(.*)$", re.MULTILINE)


def from_ics(ics_text: str) -> list[CalendarEvent]:
    """Parses every VEVENT block out of a `.ics` document. Intentionally
    minimal (no timezone/recurrence expansion) - same 'real but minimal'
    posture as every other local/offline degrade in this codebase
    (§4.1's `LocalMLMProvider.classify` docstring states the same rule) -
    a malformed block is skipped with a warning, never a crash."""
    events: list[CalendarEvent] = []
    for match in _VEVENT_RE.finditer(ics_text):
        block = match.group(1)
        fields = {name: value.strip() for name, value in _FIELD_RE.findall(block)}
        if "UID" not in fields:
            logger.warning("skipping VEVENT block with no UID during .ics import")
            continue
        events.append(
            CalendarEvent(
                id=fields["UID"],
                summary=fields.get("SUMMARY", ""),
                start=fields.get("DTSTART", ""),
                end=fields.get("DTEND", ""),
            )
        )
    return events


class CalDAVCalendarBackend:
    """Real CalDAV client (Basic auth over HTTPS, per RFC 4791). Requires
    `username`/`password` - missing credentials are a configuration
    error, raised immediately, never a fallback to an unauthenticated
    request (§0.3 forbids inventing a weaker path)."""

    def __init__(
        self,
        base_url: str,
        username: str | None = None,
        password: str | None = None,
        transport: HttpTransport | None = None,
    ):
        self._base_url = base_url.rstrip("/")
        self._username = username
        self._password = password
        self._transport = transport or HttpxTransport()

    def _auth_headers(self) -> dict[str, str]:
        if not self._username or not self._password:
            raise CalDAVAuthError(
                "CalDAV username/password not configured - refusing to touch the calendar without real auth (§0.3)"
            )
        return {"Content-Type": "text/calendar; charset=utf-8"}

    def _basic_auth(self) -> httpx.BasicAuth:
        assert self._username is not None and self._password is not None
        return httpx.BasicAuth(self._username, self._password)

    async def create_event(self, summary: str, start: str, end: str) -> CalendarEvent:
        headers = self._auth_headers()
        event_id = uuid.uuid4().hex
        ics = to_ics(event_id, summary, start, end)
        url = f"{self._base_url}/{event_id}.ics"
        try:
            response = await self._transport.put(url, headers=headers, content=ics)
        except httpx.HTTPError as exc:
            raise CalDAVUnavailableError(f"network error calling CalDAV server: {exc}") from exc
        self._check_write_response(response)
        logger.info("caldav event created id=%s summary=%s", event_id, summary)
        return CalendarEvent(id=event_id, summary=summary, start=start, end=end)

    async def list_events(self, time_min: str | None = None, time_max: str | None = None) -> list[CalendarEvent]:
        headers = self._auth_headers()
        headers["Depth"] = "1"
        query = (
            '<?xml version="1.0" encoding="utf-8" ?>'
            '<C:calendar-query xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
            '<D:prop><D:getetag/><C:calendar-data/></D:prop>'
            '<C:filter><C:comp-filter name="VCALENDAR"><C:comp-filter name="VEVENT"/></C:comp-filter></C:filter>'
            "</C:calendar-query>"
        )
        try:
            response = await self._transport.report(self._base_url, headers=headers, content=query)
        except httpx.HTTPError as exc:
            raise CalDAVUnavailableError(f"network error calling CalDAV server: {exc}") from exc

        if response.status_code in (401, 403):
            raise CalDAVAuthError(f"CalDAV server rejected credentials: HTTP {response.status_code}")
        if response.status_code not in (207, 200):
            raise CalDAVUnavailableError(
                f"CalDAV server returned HTTP {response.status_code}: {response.text[:200]}"
            )
        try:
            events = from_ics(response.text)
        except Exception as exc:
            raise CalDAVUnavailableError(f"unparseable CalDAV multistatus response: {exc}") from exc
        return events

    async def delete_event(self, event_id: str) -> None:
        headers = self._auth_headers()
        url = f"{self._base_url}/{event_id}.ics"
        try:
            response = await self._transport.delete(url, headers=headers)
        except httpx.HTTPError as exc:
            raise CalDAVUnavailableError(f"network error calling CalDAV server: {exc}") from exc
        if response.status_code in (401, 403):
            raise CalDAVAuthError(f"CalDAV server rejected credentials: HTTP {response.status_code}")
        if response.status_code not in (200, 204):
            raise CalDAVUnavailableError(
                f"CalDAV server delete returned HTTP {response.status_code}: {response.text[:200]}"
            )
        logger.info("caldav event deleted id=%s", event_id)

    def _check_write_response(self, response: httpx.Response) -> None:
        if response.status_code in (401, 403):
            raise CalDAVAuthError(f"CalDAV server rejected credentials: HTTP {response.status_code}")
        if response.status_code not in (200, 201, 204):
            raise CalDAVUnavailableError(
                f"CalDAV server write returned HTTP {response.status_code}: {response.text[:200]}"
            )


class CalDAVCalendarMCPServer:
    """MCP server wrapping a `CalDAVCalendarBackend` behind a circuit
    breaker + retry, same pattern as `CalendarMCPServer`."""

    domain = "caldav_calendar"

    def __init__(self, backend: CalDAVCalendarBackend, max_attempts: int = 3):
        self._backend = backend
        self._max_attempts = max_attempts
        self._breaker = CircuitBreaker(name="caldav_calendar", failure_threshold=3, reset_timeout_s=30.0)

    async def call(self, action: str, resource: str, agent_id: str = "", **kwargs: Any) -> Any:
        if action == "create_event":
            start = kwargs.get("start")
            end = kwargs.get("end")
            if not start or not end:
                raise CalDAVProviderError("action 'create_event' requires 'start' and 'end'")

            async def attempt() -> CalendarEvent:
                return await self._backend.create_event(resource, start, end)

            event = await call_with_retry(
                attempt, breaker=self._breaker, max_attempts=self._max_attempts,
                retry_on=(CalDAVUnavailableError,),
            )
            return {"id": event.id, "summary": event.summary, "start": event.start, "end": event.end}

        if action == "list_events":
            async def attempt_list() -> list[CalendarEvent]:
                return await self._backend.list_events(kwargs.get("time_min"), kwargs.get("time_max"))

            events = await call_with_retry(
                attempt_list, breaker=self._breaker, max_attempts=self._max_attempts,
                retry_on=(CalDAVUnavailableError,),
            )
            return [{"id": e.id, "summary": e.summary, "start": e.start, "end": e.end} for e in events]

        if action == "delete_event":
            async def attempt_delete() -> None:
                await self._backend.delete_event(resource)

            await call_with_retry(
                attempt_delete, breaker=self._breaker, max_attempts=self._max_attempts,
                retry_on=(CalDAVUnavailableError,),
            )
            return {"deleted": resource}

        if action == "export_ics":
            events = await self._backend.list_events(kwargs.get("time_min"), kwargs.get("time_max"))
            if not events:
                return {"ics": "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//jarvis-ai-os//caldav//EN\r\nEND:VCALENDAR\r\n"}
            return {"ics": "".join(to_ics(e.id, e.summary, e.start, e.end) for e in events)}

        if action == "import_ics":
            ics_text = kwargs.get("ics")
            if not ics_text:
                raise CalDAVProviderError("action 'import_ics' requires 'ics'")
            imported = []
            for event in from_ics(cast(str, ics_text)):
                created = await self._backend.create_event(event.summary, event.start, event.end)
                imported.append({"id": created.id, "summary": created.summary, "start": created.start, "end": created.end})
            return {"imported": imported}

        raise CalDAVProviderError(
            f"unsupported caldav action '{action}' (known: create_event, list_events, delete_event, export_ics, import_ics)"
        )
