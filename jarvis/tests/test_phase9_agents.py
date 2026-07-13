"""
Phase 9 (Master Prompt §5 table row 7, §4.2) - Fast-Response Agent.

Same "standalone, no gateway/broker" test shape `test_phase6_agents.py`
uses for `PlannerAgent` - this agent, like the Planner, has no MCP scopes
of its own to wire up.
"""
from __future__ import annotations

import pytest

from jarvis.agents.fast_response import FastResponseAgent, FastResponseResult
from jarvis.models.slm.local_provider import LocalSLMProvider
from jarvis.models.slm.router import SLMRouter


class FailingSLMBackend:
    async def complete(self, text, **kwargs):
        raise RuntimeError("local backend exploded")


def _agent(backend=None) -> FastResponseAgent:
    router = SLMRouter()
    router.register(LocalSLMProvider(backend=backend), is_default=True)
    return FastResponseAgent(slm=router)


@pytest.mark.asyncio
async def test_trivial_request_is_handled_directly():
    agent = _agent()
    result = await agent.handle("hello")
    assert isinstance(result, FastResponseResult)
    assert result.handled is True
    assert result.text == "Hello! How can I help?"
    assert result.escalate_reason is None


@pytest.mark.asyncio
async def test_non_trivial_request_escalates_rather_than_answering():
    agent = _agent()
    result = await agent.handle("please research the fall of the Roman Empire in detail")
    assert result.handled is False
    assert result.text is None
    assert result.escalate_reason is not None


@pytest.mark.asyncio
async def test_short_but_action_bearing_request_escalates_not_answered_locally():
    """A short request that would still require real-world capability
    (e.g. deleting files) must never be silently handled by an agent with
    zero MCP scopes (§10.1) - it must escalate."""
    agent = _agent()
    result = await agent.handle("delete my files")
    assert result.handled is False


@pytest.mark.asyncio
async def test_slm_failure_escalates_rather_than_raising():
    """The agent's own top-level guarantee: an SLM outage on a trivial
    request degrades to escalation, it never crashes the caller and never
    swallows the request silently (§0.2)."""
    agent = _agent(backend=FailingSLMBackend())
    result = await agent.handle("hi")
    assert result.handled is False
    assert "SLM unavailable" in result.escalate_reason


@pytest.mark.asyncio
async def test_agent_has_no_gateway_or_broker_and_no_mcp_scopes():
    """§5 table row 7: MCP servers used = 'None - device-local only'."""
    agent = _agent()
    assert not hasattr(agent, "gateway")
    assert not hasattr(agent, "broker")
