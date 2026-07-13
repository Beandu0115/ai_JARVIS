"""
Phase 7 (Master Prompt §10.2, §13, §14): automation/LAM sandbox.

Per §0.7 ("sandboxing/secrets/audit are not phase 2") and the same pattern
`test_phase6_shell_sandbox.py` set for the shell server, this file proves
the four §10.2 mitigations for LAM/input-injection - disposable sessions,
explicit per-session grant, a visible indicator, and a hard kill switch -
with no agent involved at all, before `agents/vision_automation.py` is
allowed to be exercised (that's `test_phase7_agents.py`).
"""
from __future__ import annotations

import pytest

from jarvis.lam.input_control import (
    InputControlCenter,
    NoActiveInputSessionError,
)
from jarvis.mcp.gateway.gateway import MCPGateway
from jarvis.mcp.servers.automation_server import (
    AutomationExecutionError,
    AutomationMCPServer,
    AutomationViolationError,
)
from jarvis.security.input_indicator import InputControlIndicator
from jarvis.security.kill_switch import KillSwitch, KillSwitchEngaged
from jarvis.security.permission_broker import PermissionBroker, PermissionDenied, Scope


def _make_server(tmp_path):
    indicator = InputControlIndicator(render_path=tmp_path / "indicator.html")
    kill_switch = KillSwitch()
    center = InputControlCenter(indicator, kill_switch)
    server = AutomationMCPServer(center)
    return server, center, indicator, kill_switch


def _make_gateway_with_automation(server) -> tuple[MCPGateway, PermissionBroker]:
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(server)
    return gateway, broker


# ---------------------------------------------------------------------------
# Disposable browser sessions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_browser_sessions_are_isolated_per_resource(tmp_path):
    server, *_ = _make_server(tmp_path)
    await server.call("browser.navigate", "session-a", url="https://a.example.com")
    await server.call("browser.navigate", "session-b", url="https://b.example.com")

    backend_a = server._browser_sessions["session-a"]
    backend_b = server._browser_sessions["session-b"]
    assert backend_a is not backend_b
    assert backend_a.history == ["navigate:https://a.example.com"]
    assert backend_b.history == ["navigate:https://b.example.com"]


@pytest.mark.asyncio
async def test_browser_close_discards_the_session_a_new_one_is_fresh(tmp_path):
    server, *_ = _make_server(tmp_path)
    await server.call("browser.navigate", "session-a", url="https://a.example.com")
    first_backend = server._browser_sessions["session-a"]

    await server.call("browser.close", "session-a")
    assert "session-a" not in server._browser_sessions

    await server.call("browser.navigate", "session-a", url="https://a.example.com/again")
    second_backend = server._browser_sessions["session-a"]
    assert second_backend is not first_backend
    assert second_backend.history == ["navigate:https://a.example.com/again"]


@pytest.mark.asyncio
async def test_browser_read_before_navigate_is_a_real_error_not_empty_text(tmp_path):
    server, *_ = _make_server(tmp_path)
    with pytest.raises(AutomationExecutionError):
        await server.call("browser.read", "session-a")


@pytest.mark.asyncio
async def test_unknown_automation_action_is_rejected(tmp_path):
    server, *_ = _make_server(tmp_path)
    with pytest.raises(AutomationViolationError):
        await server.call("browser.teleport", "session-a")


# ---------------------------------------------------------------------------
# Permission broker: out-of-scope resource is denied before the server sees it
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gateway_rejects_out_of_scope_automation_call(tmp_path):
    server, *_ = _make_server(tmp_path)
    gateway, broker = _make_gateway_with_automation(server)
    broker.grant("agent.vision", Scope("automation", "browser.navigate", "session-a"))

    with pytest.raises(PermissionDenied):
        await gateway.call(
            "agent.vision", domain="automation", action="browser.navigate",
            resource="session-b", url="https://evil.example.com",
        )
    assert "session-b" not in server._browser_sessions


# ---------------------------------------------------------------------------
# Explicit per-session input-control grant (§10.2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_input_action_without_acquire_is_denied(tmp_path):
    server, *_ = _make_server(tmp_path)
    with pytest.raises(NoActiveInputSessionError):
        await server.call("input.click", "session-a", agent_id="agent.vision", x=10, y=10)


@pytest.mark.asyncio
async def test_input_acquire_then_click_succeeds_and_is_recorded(tmp_path):
    server, center, indicator, _ = _make_server(tmp_path)
    await server.call("input.acquire", "session-a", agent_id="agent.vision")
    assert center.is_active("session-a")
    assert indicator.is_active()

    await server.call("input.click", "session-a", agent_id="agent.vision", x=15, y=20)
    desktop = server._desktop_sessions["session-a"]
    assert ("click", "15", "20", "left") in desktop.history


@pytest.mark.asyncio
async def test_one_agent_cannot_use_another_agents_acquired_session(tmp_path):
    server, *_ = _make_server(tmp_path)
    await server.call("input.acquire", "session-a", agent_id="agent.vision")
    with pytest.raises(NoActiveInputSessionError):
        await server.call("input.click", "session-a", agent_id="agent.imposter", x=1, y=1)


@pytest.mark.asyncio
async def test_input_release_clears_session_and_indicator(tmp_path):
    server, center, indicator, _ = _make_server(tmp_path)
    await server.call("input.acquire", "session-a", agent_id="agent.vision")
    await server.call("input.release", "session-a", agent_id="agent.vision")

    assert not center.is_active("session-a")
    assert not indicator.is_active()
    with pytest.raises(NoActiveInputSessionError):
        await server.call("input.click", "session-a", agent_id="agent.vision", x=1, y=1)


# ---------------------------------------------------------------------------
# Visible indicator (§10.2, §14 trigger check) - a real rendered surface
# ---------------------------------------------------------------------------


def test_indicator_renders_a_real_file_that_changes_with_state(tmp_path):
    render_path = tmp_path / "indicator.html"
    indicator = InputControlIndicator(render_path=render_path)

    assert render_path.exists()
    idle_html = render_path.read_text()
    assert "idle" in idle_html
    assert "ACTIVE" not in idle_html

    indicator.activate(agent_id="agent.vision", session_id="session-a")
    active_html = render_path.read_text()
    assert "ACTIVE" in active_html
    assert "agent.vision" in active_html
    assert active_html != idle_html

    indicator.deactivate()
    final_html = render_path.read_text()
    assert "idle" in final_html
    assert "ACTIVE" not in final_html


# ---------------------------------------------------------------------------
# Hard kill switch (§10.2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_kill_switch_blocks_new_acquisitions(tmp_path):
    server, center, _, kill_switch = _make_server(tmp_path)
    kill_switch.trip("test: emergency stop")

    with pytest.raises(KillSwitchEngaged):
        await server.call("input.acquire", "session-a", agent_id="agent.vision")


@pytest.mark.asyncio
async def test_kill_switch_immediately_stops_an_already_active_session(tmp_path):
    server, center, indicator, kill_switch = _make_server(tmp_path)
    await server.call("input.acquire", "session-a", agent_id="agent.vision")
    assert center.is_active("session-a")

    kill_switch.trip("test: emergency stop")

    # The session is cleared, not just blocked going forward.
    assert not center.is_active("session-a")
    assert not indicator.is_active()
    with pytest.raises(KillSwitchEngaged):
        await server.call("input.click", "session-a", agent_id="agent.vision", x=1, y=1)


@pytest.mark.asyncio
async def test_kill_switch_reset_allows_a_fresh_acquire_but_never_auto_resumes(tmp_path):
    server, center, _, kill_switch = _make_server(tmp_path)
    await server.call("input.acquire", "session-a", agent_id="agent.vision")
    kill_switch.trip("test")
    assert not center.is_active("session-a")

    kill_switch.reset("test: cleared")
    # Still not active - reset does not resurrect the old session.
    assert not center.is_active("session-a")

    await server.call("input.acquire", "session-a", agent_id="agent.vision")
    assert center.is_active("session-a")


def test_kill_switch_never_auto_clears_itself():
    kill_switch = KillSwitch()
    kill_switch.trip("test")
    assert kill_switch.is_tripped()
    # No amount of time passing clears it - only an explicit reset() does.
    assert kill_switch.is_tripped()
    kill_switch.reset("test")
    assert not kill_switch.is_tripped()
