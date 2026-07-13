"""
Phase 7 (Master Prompt §5, §13): Vision/Automation Agent.

Assumes `test_phase7_automation_sandbox.py` is already green (§0.7) - this
file only exercises the agent-level wrapper around an already-proven
sandbox, same relationship `test_phase6_agents.py` has to the shell
sandbox tests.
"""
from __future__ import annotations

import pytest

from jarvis.agents.vision_automation import (
    InputControlNotAcquiredError,
    VisionAutomationAgent,
)
from jarvis.lam.input_control import InputControlCenter
from jarvis.mcp.gateway.gateway import MCPGateway, ToolExecutionError
from jarvis.mcp.servers.automation_server import AutomationMCPServer
from jarvis.security.input_indicator import InputControlIndicator
from jarvis.security.kill_switch import KillSwitch
from jarvis.security.permission_broker import PermissionBroker, PermissionDenied, Scope
from jarvis.vision.router.sam_router import SAMRouter
from jarvis.vision.router.vlm_router import VLMRouter
from jarvis.vision.sam.local_provider import LocalSAMProvider
from jarvis.vision.vlm.local_provider import LocalVLMProvider

FAKE_IMAGE = b"\x89PNG-not-a-real-file-but-real-bytes"


def _wire_agent(tmp_path, session_id: str = "task-1") -> VisionAutomationAgent:
    indicator = InputControlIndicator(render_path=tmp_path / "indicator.html")
    kill_switch = KillSwitch()
    center = InputControlCenter(indicator, kill_switch)
    server = AutomationMCPServer(center)

    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(server)

    vlm_router = VLMRouter()
    vlm_router.register(LocalVLMProvider(), is_default=True)
    sam_router = SAMRouter()
    sam_router.register(LocalSAMProvider(), is_default=True)

    return VisionAutomationAgent(
        agent_id="agent.vision",
        gateway=gateway,
        broker=broker,
        vlm_router=vlm_router,
        sam_router=sam_router,
        session_id=session_id,
    )


@pytest.mark.asyncio
async def test_agent_declares_its_scopes_up_front_and_nothing_wider(tmp_path):
    agent = _wire_agent(tmp_path, session_id="task-1")

    assert agent.broker.check(agent.agent_id, Scope("automation", "browser.navigate", "task-1"))
    assert agent.broker.check(agent.agent_id, Scope("automation", "input.click", "task-1"))
    # §10.1: no blanket access - a different session id was never granted.
    assert not agent.broker.check(agent.agent_id, Scope("automation", "browser.navigate", "task-2"))


@pytest.mark.asyncio
async def test_describe_screen_uses_the_local_vlm(tmp_path):
    agent = _wire_agent(tmp_path)
    result = await agent.describe_screen(FAKE_IMAGE)
    assert result.text
    assert result.tier == "local"


@pytest.mark.asyncio
async def test_locate_elements_uses_the_local_sam(tmp_path):
    agent = _wire_agent(tmp_path)
    regions = await agent.locate_elements(FAKE_IMAGE)
    assert len(regions) > 0
    assert all(len(r.bbox) == 4 for r in regions)


@pytest.mark.asyncio
async def test_navigate_and_read_page_text_round_trip(tmp_path):
    agent = _wire_agent(tmp_path)
    nav_result = await agent.navigate("https://example.com/dashboard")
    assert nav_result["url"] == "https://example.com/dashboard"

    text = await agent.read_page_text()
    assert "example.com/dashboard" in text


@pytest.mark.asyncio
async def test_agent_cannot_act_on_a_session_it_was_not_granted(tmp_path):
    agent = _wire_agent(tmp_path, session_id="task-1")
    # Directly forging a call for a different resource - broker must still
    # deny it, agent-level convenience methods never bypass the broker.
    with pytest.raises(PermissionDenied):
        await agent.gateway.call(
            agent.agent_id, domain="automation", action="browser.navigate",
            resource="task-999", url="https://evil.example.com",
        )


@pytest.mark.asyncio
async def test_click_region_requires_acquire_input_control_first(tmp_path):
    from jarvis.vision.sam.base import Region

    agent = _wire_agent(tmp_path)
    region = Region(bbox=(10.0, 10.0, 20.0, 20.0), score=0.9)

    with pytest.raises(InputControlNotAcquiredError):
        await agent.click_region(region)


@pytest.mark.asyncio
async def test_full_acquire_click_release_flow_turns_indicator_on_then_off(tmp_path):
    from jarvis.vision.sam.base import Region

    render_path = tmp_path / "indicator.html"
    agent = _wire_agent(tmp_path)
    region = Region(bbox=(10.0, 10.0, 20.0, 20.0), score=0.9)

    await agent.acquire_input_control()
    assert "ACTIVE" in render_path.read_text()

    click_result = await agent.click_region(region)
    assert click_result["clicked_at"] == (20.0, 20.0)

    await agent.release_input_control()
    assert "idle" in render_path.read_text()


@pytest.mark.asyncio
async def test_kill_switch_stops_the_agent_mid_session(tmp_path):
    indicator = InputControlIndicator(render_path=tmp_path / "indicator.html")
    kill_switch = KillSwitch()
    center = InputControlCenter(indicator, kill_switch)
    server = AutomationMCPServer(center)

    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(server)

    vlm_router = VLMRouter()
    vlm_router.register(LocalVLMProvider(), is_default=True)
    sam_router = SAMRouter()
    sam_router.register(LocalSAMProvider(), is_default=True)

    agent = VisionAutomationAgent(
        agent_id="agent.vision", gateway=gateway, broker=broker,
        vlm_router=vlm_router, sam_router=sam_router, session_id="task-1",
    )

    from jarvis.vision.sam.base import Region

    region = Region(bbox=(0.0, 0.0, 10.0, 10.0), score=0.5)
    await agent.acquire_input_control()

    kill_switch.trip("operator: emergency stop")

    with pytest.raises(ToolExecutionError):
        await agent.click_region(region)
    assert not indicator.is_active()
