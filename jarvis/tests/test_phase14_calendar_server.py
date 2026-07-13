"""
Phase 14 (Master Prompt §4.1, §21): Calendar MCP server.

Same forced-failure discipline as `test_phase8_email_server.py`: missing
or rejected credentials, network failure, non-2xx, and malformed
responses must all raise distinct, visible exceptions - never an
empty/placeholder result. `list_events` returning `[]` is only exercised
as a legitimate empty-calendar result, never produced via a swallowed
exception.
"""
from __future__ import annotations

import httpx
import pytest

from jarvis.mcp.servers.calendar_server import (
    CalendarAuthError,
    CalendarMCPServer,
    CalendarProviderError,
    CalendarUnavailableError,
    GoogleCalendarProvider,
)


class FakeTransport:
    def __init__(self, response: httpx.Response | None = None, raise_exc: Exception | None = None):
        self._response = response
        self._raise_exc = raise_exc
        self.calls = 0

    async def get(self, url, *, headers, params):
        self.calls += 1
        if self._raise_exc:
            raise self._raise_exc
        return self._response

    async def post(self, url, *, headers, json):
        self.calls += 1
        if self._raise_exc:
            raise self._raise_exc
        return self._response

    async def delete(self, url, *, headers):
        self.calls += 1
        if self._raise_exc:
            raise self._raise_exc
        return self._response


def _ok_create_response(event_id: str = "evt-1") -> httpx.Response:
    return httpx.Response(200, json={"id": event_id}, request=httpx.Request("POST", "https://x"))


def _ok_list_response(items: list[dict] | None = None) -> httpx.Response:
    return httpx.Response(200, json={"items": items or []}, request=httpx.Request("GET", "https://x"))


def _ok_delete_response() -> httpx.Response:
    return httpx.Response(204, request=httpx.Request("DELETE", "https://x"))


# ---------------------------------------------------------------------------
# Provider-level forced-failure tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_oauth_token_raises_auth_error():
    provider = GoogleCalendarProvider(oauth_token=None, transport=FakeTransport(_ok_create_response()))
    with pytest.raises(CalendarAuthError):
        await provider.create_event("meeting", "2026-01-01T10:00:00Z", "2026-01-01T11:00:00Z")


@pytest.mark.asyncio
async def test_rejected_token_401_raises_auth_error():
    bad = httpx.Response(401, text="unauthorized", request=httpx.Request("GET", "https://x"))
    provider = GoogleCalendarProvider(oauth_token="bad-token", transport=FakeTransport(bad))
    with pytest.raises(CalendarAuthError):
        await provider.list_events()


@pytest.mark.asyncio
async def test_network_down_raises_unavailable_error():
    transport = FakeTransport(raise_exc=httpx.ConnectError("connection refused"))
    provider = GoogleCalendarProvider(oauth_token="real-token", transport=transport)
    with pytest.raises(CalendarUnavailableError):
        await provider.create_event("x", "2026-01-01T10:00:00Z", "2026-01-01T11:00:00Z")


@pytest.mark.asyncio
async def test_non_2xx_raises_unavailable_error():
    server_error = httpx.Response(500, text="internal error", request=httpx.Request("GET", "https://x"))
    provider = GoogleCalendarProvider(oauth_token="real-token", transport=FakeTransport(server_error))
    with pytest.raises(CalendarUnavailableError):
        await provider.list_events()


@pytest.mark.asyncio
async def test_malformed_create_response_raises_unavailable_error_not_empty():
    garbage = httpx.Response(200, json={"unexpected": "shape"}, request=httpx.Request("POST", "https://x"))
    provider = GoogleCalendarProvider(oauth_token="real-token", transport=FakeTransport(garbage))
    with pytest.raises(CalendarUnavailableError):
        await provider.create_event("x", "2026-01-01T10:00:00Z", "2026-01-01T11:00:00Z")


@pytest.mark.asyncio
async def test_malformed_list_response_raises_unavailable_error_not_empty_list():
    """The failure this whole discipline exists to prevent: a malformed
    body must never quietly become a `[]` that looks like 'no events'."""
    garbage = httpx.Response(200, json={"unexpected": "shape"}, request=httpx.Request("GET", "https://x"))
    provider = GoogleCalendarProvider(oauth_token="real-token", transport=FakeTransport(garbage))
    with pytest.raises(CalendarUnavailableError):
        await provider.list_events()


@pytest.mark.asyncio
async def test_empty_calendar_is_a_legitimate_result_not_an_error():
    provider = GoogleCalendarProvider(oauth_token="real-token", transport=FakeTransport(_ok_list_response([])))
    events = await provider.list_events()
    assert events == []


@pytest.mark.asyncio
async def test_delete_rejected_credentials_raises_auth_error():
    bad = httpx.Response(403, text="forbidden", request=httpx.Request("DELETE", "https://x"))
    provider = GoogleCalendarProvider(oauth_token="bad-token", transport=FakeTransport(bad))
    with pytest.raises(CalendarAuthError):
        await provider.delete_event("evt-1")


# ---------------------------------------------------------------------------
# Server-level: actions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_server_create_event_action():
    provider = GoogleCalendarProvider(oauth_token="real-token", transport=FakeTransport(_ok_create_response("evt-9")))
    server = CalendarMCPServer(provider)
    result = await server.call(
        "create_event", "Team sync", start="2026-01-01T10:00:00Z", end="2026-01-01T11:00:00Z"
    )
    assert result == {"id": "evt-9", "summary": "Team sync", "start": "2026-01-01T10:00:00Z", "end": "2026-01-01T11:00:00Z"}


@pytest.mark.asyncio
async def test_server_create_event_requires_start_and_end():
    provider = GoogleCalendarProvider(oauth_token="real-token", transport=FakeTransport(_ok_create_response()))
    server = CalendarMCPServer(provider)
    with pytest.raises(CalendarProviderError):
        await server.call("create_event", "Team sync")


@pytest.mark.asyncio
async def test_server_list_events_action():
    items = [{"id": "e1", "summary": "Standup", "start": {"dateTime": "2026-01-01T09:00:00Z"}, "end": {"dateTime": "2026-01-01T09:15:00Z"}}]
    provider = GoogleCalendarProvider(oauth_token="real-token", transport=FakeTransport(_ok_list_response(items)))
    server = CalendarMCPServer(provider)
    result = await server.call("list_events", "*")
    assert result == [{"id": "e1", "summary": "Standup", "start": "2026-01-01T09:00:00Z", "end": "2026-01-01T09:15:00Z"}]


@pytest.mark.asyncio
async def test_server_delete_event_action():
    provider = GoogleCalendarProvider(oauth_token="real-token", transport=FakeTransport(_ok_delete_response()))
    server = CalendarMCPServer(provider)
    result = await server.call("delete_event", "evt-1")
    assert result == {"deleted": "evt-1"}


@pytest.mark.asyncio
async def test_server_rejects_unsupported_action():
    provider = GoogleCalendarProvider(oauth_token="real-token", transport=FakeTransport(_ok_create_response()))
    server = CalendarMCPServer(provider)
    with pytest.raises(CalendarProviderError):
        await server.call("reschedule_everything", "*")
