"""
Phase 25 (§25): CalDAV calendar sync.

Definition of Done this file proves: the contract-test triad (§15.1
layer 2) passes for the new backend - in-scope success, out-of-scope
rejection, forced-failure typed error (e.g., CalDAV server unreachable) -
same bar every other MCP server in this codebase was held to from
Phase 1 onward.
"""
from __future__ import annotations

import httpx
import pytest

from jarvis.mcp.gateway.gateway import MCPGateway, ToolExecutionError
from jarvis.mcp.servers.caldav_calendar_server import (
    CalDAVAuthError,
    CalDAVCalendarBackend,
    CalDAVCalendarMCPServer,
    CalDAVProviderError,
    CalDAVUnavailableError,
    from_ics,
    to_ics,
)
from jarvis.security.permission_broker import PermissionBroker, PermissionDenied, Scope


class FakeTransport:
    def __init__(self, response: httpx.Response | None = None, raise_exc: Exception | None = None):
        self._response = response
        self._raise_exc = raise_exc
        self.calls = 0

    async def put(self, url, *, headers, content):
        self.calls += 1
        if self._raise_exc:
            raise self._raise_exc
        return self._response

    async def delete(self, url, *, headers):
        self.calls += 1
        if self._raise_exc:
            raise self._raise_exc
        return self._response

    async def report(self, url, *, headers, content):
        self.calls += 1
        if self._raise_exc:
            raise self._raise_exc
        return self._response


def _multistatus_response(events: list[tuple[str, str, str, str]]) -> httpx.Response:
    body = "".join(to_ics(eid, summary, start, end) for eid, summary, start, end in events)
    return httpx.Response(207, text=body, request=httpx.Request("REPORT", "https://x"))


def _ok_write_response() -> httpx.Response:
    return httpx.Response(201, text="", request=httpx.Request("PUT", "https://x"))


# ---------------------------------------------------------------------------
# .ics helpers (pure text, no network)
# ---------------------------------------------------------------------------


def test_to_ics_round_trips_through_from_ics():
    ics = to_ics("evt-1", "Standup", "20260712T090000Z", "20260712T093000Z")
    parsed = from_ics(ics)
    assert len(parsed) == 1
    assert parsed[0].id == "evt-1"
    assert parsed[0].summary == "Standup"
    assert parsed[0].start == "20260712T090000Z"


def test_from_ics_skips_malformed_block_without_crashing():
    broken = "BEGIN:VEVENT\r\nSUMMARY:no uid here\r\nEND:VEVENT\r\n"
    assert from_ics(broken) == []


# ---------------------------------------------------------------------------
# Provider-level forced-failure tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_credentials_raises_auth_error():
    backend = CalDAVCalendarBackend("https://caldav.example.com/cal", transport=FakeTransport(_ok_write_response()))
    with pytest.raises(CalDAVAuthError):
        await backend.create_event("Meeting", "20260712T090000Z", "20260712T100000Z")


@pytest.mark.asyncio
async def test_rejected_credentials_401_raises_auth_error():
    bad = httpx.Response(401, text="unauthorized", request=httpx.Request("PUT", "https://x"))
    backend = CalDAVCalendarBackend(
        "https://caldav.example.com/cal", username="u", password="p", transport=FakeTransport(bad)
    )
    with pytest.raises(CalDAVAuthError):
        await backend.create_event("Meeting", "20260712T090000Z", "20260712T100000Z")


@pytest.mark.asyncio
async def test_network_down_raises_unavailable_error():
    transport = FakeTransport(raise_exc=httpx.ConnectError("connection refused"))
    backend = CalDAVCalendarBackend("https://caldav.example.com/cal", username="u", password="p", transport=transport)
    with pytest.raises(CalDAVUnavailableError):
        await backend.create_event("Meeting", "20260712T090000Z", "20260712T100000Z")


@pytest.mark.asyncio
async def test_non_2xx_raises_unavailable_error():
    server_error = httpx.Response(500, text="boom", request=httpx.Request("PUT", "https://x"))
    backend = CalDAVCalendarBackend(
        "https://caldav.example.com/cal", username="u", password="p", transport=FakeTransport(server_error)
    )
    with pytest.raises(CalDAVUnavailableError):
        await backend.create_event("Meeting", "20260712T090000Z", "20260712T100000Z")


@pytest.mark.asyncio
async def test_create_event_success_returns_real_event():
    transport = FakeTransport(_ok_write_response())
    backend = CalDAVCalendarBackend("https://caldav.example.com/cal", username="u", password="p", transport=transport)
    event = await backend.create_event("Standup", "20260712T090000Z", "20260712T093000Z")
    assert event.summary == "Standup"
    assert event.id
    assert transport.calls == 1


@pytest.mark.asyncio
async def test_list_events_parses_multistatus_ics_response():
    transport = FakeTransport(
        _multistatus_response([("evt-1", "Standup", "20260712T090000Z", "20260712T093000Z")])
    )
    backend = CalDAVCalendarBackend("https://caldav.example.com/cal", username="u", password="p", transport=transport)
    events = await backend.list_events()
    assert len(events) == 1
    assert events[0].id == "evt-1"


@pytest.mark.asyncio
async def test_delete_event_success():
    transport = FakeTransport(httpx.Response(204, request=httpx.Request("DELETE", "https://x")))
    backend = CalDAVCalendarBackend("https://caldav.example.com/cal", username="u", password="p", transport=transport)
    await backend.delete_event("evt-1")
    assert transport.calls == 1


# ---------------------------------------------------------------------------
# MCP-server-level: unsupported action
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unsupported_action_raises_provider_error():
    backend = CalDAVCalendarBackend("https://caldav.example.com/cal", username="u", password="p", transport=FakeTransport())
    server = CalDAVCalendarMCPServer(backend=backend)
    with pytest.raises(CalDAVProviderError):
        await server.call("not_a_real_action", "*")


# ---------------------------------------------------------------------------
# Contract-test triad (§15.1 layer 2), through the real gateway/broker
# ---------------------------------------------------------------------------


def _build_gateway() -> tuple[MCPGateway, PermissionBroker, CalDAVCalendarMCPServer, FakeTransport]:
    transport = FakeTransport(_ok_write_response())
    backend = CalDAVCalendarBackend("https://caldav.example.com/cal", username="u", password="p", transport=transport)
    server = CalDAVCalendarMCPServer(backend=backend)
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(server)
    return gateway, broker, server, transport


@pytest.mark.asyncio
async def test_contract_in_scope_success():
    gateway, broker, server, transport = _build_gateway()
    broker.grant("agent.system", Scope("caldav_calendar", "create_event", "*"))

    result = await gateway.call("agent.system", domain="caldav_calendar", action="create_event", resource="Standup",
                                 start="20260712T090000Z", end="20260712T093000Z")
    assert result["summary"] == "Standup"


@pytest.mark.asyncio
async def test_contract_out_of_scope_rejection():
    gateway, broker, server, transport = _build_gateway()
    # No grant issued at all - the exact "out-of-scope" case.
    with pytest.raises(PermissionDenied):
        await gateway.call("agent.system", domain="caldav_calendar", action="create_event", resource="Standup",
                            start="20260712T090000Z", end="20260712T093000Z")
    assert transport.calls == 0  # denied before the backend was ever touched


@pytest.mark.asyncio
async def test_contract_forced_failure_typed_error_through_gateway():
    transport = FakeTransport(raise_exc=httpx.ConnectError("connection refused"))
    backend = CalDAVCalendarBackend("https://caldav.example.com/cal", username="u", password="p", transport=transport)
    server = CalDAVCalendarMCPServer(backend=backend)
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(server)
    broker.grant("agent.system", Scope("caldav_calendar", "create_event", "*"))

    with pytest.raises(ToolExecutionError):
        await gateway.call("agent.system", domain="caldav_calendar", action="create_event", resource="Standup",
                            start="20260712T090000Z", end="20260712T093000Z")


@pytest.mark.asyncio
async def test_export_then_import_ics_round_trips_through_server():
    transport = FakeTransport(
        _multistatus_response([("evt-1", "Standup", "20260712T090000Z", "20260712T093000Z")])
    )
    backend = CalDAVCalendarBackend("https://caldav.example.com/cal", username="u", password="p", transport=transport)
    server = CalDAVCalendarMCPServer(backend=backend)

    exported = await server.call("export_ics", "*")
    assert "Standup" in exported["ics"]

    # re-point the transport at a write-success response for the import leg
    backend._transport = FakeTransport(_ok_write_response())
    imported = await server.call("import_ics", "*", ics=exported["ics"])
    assert len(imported["imported"]) == 1
    assert imported["imported"][0]["summary"] == "Standup"
