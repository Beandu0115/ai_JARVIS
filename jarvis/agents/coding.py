"""
Coding Agent (Master Prompt §5, table row 2).

"Writes/debugs/refactors/tests code, runs builds" - backed by an LLM
(code-tuned) + LAM, using the shell/terminal MCP server (tightest sandbox
of all, §10.2) and the filesystem MCP server, both scoped to this agent's
project directory only.

Per §0.7 / §13 Phase 6's Definition of Done: this agent is only allowed to
exist because `jarvis/mcp/servers/shell_server.py` already has a passing
sandbox-escape test suite
(`jarvis/tests/test_phase6_shell_sandbox.py`) - the sandbox was built and
proven *first*. This file adds no new execution path of its own; it is a
thin, scoped convenience wrapper around `MCPGateway.call` for the
"filesystem" and "shell" domains.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from jarvis.agents.base import Agent
from jarvis.security.permission_broker import Scope


@dataclass
class CodingAgent(Agent):
    project_dir: str = ""

    def __post_init__(self) -> None:
        if not self.project_dir:
            raise ValueError("CodingAgent requires a project_dir to scope its grants to")
        # Declared up front, exactly the project directory - never "*"
        # (§5: "never inherited implicitly", §10.1: no blanket access).
        self.grant(Scope("filesystem", "read", self.project_dir))
        self.grant(Scope("filesystem", "write", self.project_dir))
        self.grant(Scope("shell", "run", self.project_dir))

    async def read_file(self, path: str) -> str:
        return cast(str, await self.gateway.call(
            self.agent_id, domain="filesystem", action="read", resource=path
        ))

    async def write_file(self, path: str, content: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self.gateway.call(
            self.agent_id, domain="filesystem", action="write", resource=path, content=content
        ))

    async def run_command(self, command: str) -> dict[str, Any]:
        """Runs `command` inside the sandboxed shell MCP server, scoped to
        this agent's project directory. Non-zero exit is a real, legitimate
        result (a failing test run, a lint error) - not an exception; only
        a caught sandbox violation or execution failure raises (§0.2)."""
        return cast(dict[str, Any], await self.gateway.call(
            self.agent_id,
            domain="shell",
            action="run",
            resource=self.project_dir,
            command=command,
        ))

    async def run_tests(self, test_command: str = "pytest -q") -> dict[str, Any]:
        return await self.run_command(test_command)
