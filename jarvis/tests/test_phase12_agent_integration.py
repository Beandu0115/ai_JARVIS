"""
Phase 12 (Master Prompt §21) - `Agent` base class memory/skills hooks.

Verifies the thin pass-through helpers added to `jarvis.agents.base.Agent`:
they work when a `MemoryStore`/`SkillsRegistry` is configured, and they
raise loudly (never silently no-op) when one isn't - per §0.2 applied to
this integration point specifically.
"""
from __future__ import annotations

import pytest

from jarvis.agents.base import Agent
from jarvis.mcp.gateway.gateway import MCPGateway
from jarvis.memory.skills import SkillsRegistry
from jarvis.memory.store import MemoryStore
from jarvis.rag.embeddings import HashingEmbedder
from jarvis.security.permission_broker import PermissionBroker


def _bare_agent(**kwargs: object) -> Agent:
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    return Agent(agent_id="agent.test", gateway=gateway, broker=broker, **kwargs)  # type: ignore[arg-type]


def test_agent_without_memory_raises_on_remember():
    agent = _bare_agent()
    with pytest.raises(RuntimeError):
        agent.remember("should fail, no memory configured")


def test_agent_without_skills_raises_on_find_skill():
    agent = _bare_agent()
    with pytest.raises(RuntimeError):
        agent.find_skill("anything")


def test_agent_remember_and_recall_round_trip():
    memory = MemoryStore(embedder=HashingEmbedder())
    agent = _bare_agent(memory=memory)

    agent.remember("The deploy key lives in the vault.", kind="fact")
    results = agent.recall("deploy key")
    assert results
    assert "vault" in results[0][0].text


def test_agent_find_skill_and_record_outcome():
    skills = SkillsRegistry(embedder=HashingEmbedder())
    agent = _bare_agent(skills=skills)

    skill = skills.register(
        "restart_service", "restart a crashed service", steps=["systemctl restart"]
    )
    matches = agent.find_skill("restart_service")
    assert matches and matches[0][0].id == skill.id

    updated = agent.record_skill_outcome(skill.id, success=True)
    assert updated.success_count == 1
