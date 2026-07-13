"""
Agent base (Master Prompt §5).

"Each agent's MCP scopes are declared up front and granted by the
permission broker (§10) - never inherited implicitly." Every agent in this
package calls tools exclusively through `self.gateway` - never a direct
API/subprocess call embedded in agent code (§3, final bullet) - so the
permission model stays enforceable in one place (the broker + gateway)
instead of scattered across every agent's implementation.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from jarvis.mcp.gateway.gateway import MCPGateway
from jarvis.memory.skills import SkillsRegistry, SkillVersion
from jarvis.memory.store import MemoryRecord, MemoryStore
from jarvis.security.permission_broker import PermissionBroker, Scope

logger = logging.getLogger("jarvis.agents")


@dataclass
class Agent:
    agent_id: str
    gateway: MCPGateway
    broker: PermissionBroker
    granted_scopes: list[Scope] = field(default_factory=list, repr=False)
    # Phase 12 (§21): both optional and in-process, exactly like Phase 3's
    # RAGPipeline (§7's Analysis Agent row already calls RAG directly, no
    # MCP server) - memory/skills are not external tools an agent could
    # misuse across a permission boundary, so they are plain attributes,
    # not gateway-mediated scopes. `None` means "this agent doesn't use
    # memory/skills", not "memory is broken" - callers must check before
    # using, same as `mcp_gateway: MCPGateway | None` in the UI layer (§11).
    memory: MemoryStore | None = None
    skills: SkillsRegistry | None = None

    def grant(self, scope: Scope) -> None:
        """Declare one of this agent's up-front scopes (§5). Intended to be
        called by whoever wires the agent together (e.g. at boot), not by
        the agent mid-task - an agent never grants itself new capability."""
        self.broker.grant(self.agent_id, scope)
        self.granted_scopes.append(scope)
        logger.info("agent scopes declared agent=%s scope=%s", self.agent_id, scope)

    # -- Phase 12 helpers (§21) --------------------------------------------
    # Thin, explicit pass-throughs - never a silent no-op when memory/skills
    # aren't wired (§0.2): calling these without a store configured raises
    # loudly rather than pretending the write/read happened.

    def remember(self, text: str, **kwargs: object) -> MemoryRecord:
        if self.memory is None:
            raise RuntimeError(f"agent {self.agent_id!r} has no MemoryStore configured")
        return self.memory.remember(text, **kwargs)  # type: ignore[arg-type]

    def recall(self, query: str, **kwargs: object) -> list[tuple[MemoryRecord, float]]:
        if self.memory is None:
            raise RuntimeError(f"agent {self.agent_id!r} has no MemoryStore configured")
        return self.memory.recall(query, **kwargs)  # type: ignore[arg-type]

    def find_skill(self, query: str, *, top_k: int = 3) -> list[tuple[SkillVersion, float]]:
        if self.skills is None:
            raise RuntimeError(f"agent {self.agent_id!r} has no SkillsRegistry configured")
        return self.skills.match(query, top_k=top_k)

    def record_skill_outcome(self, skill_id: str, *, success: bool) -> SkillVersion:
        if self.skills is None:
            raise RuntimeError(f"agent {self.agent_id!r} has no SkillsRegistry configured")
        return self.skills.record_outcome(skill_id, success=success)
