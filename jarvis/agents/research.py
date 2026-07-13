"""
Research Agent (Master Prompt §5, table row 3).

"Web research, multi-source synthesis, fact-checking" - backed by an LLM +
browser automation, using the search/research MCP server (Phase 2, already
live - real API, never scraping, §0.3) and the browser MCP server.

The browser/automation MCP server doesn't exist yet: per §3 it "wraps
LAM's browser control", and LAM doesn't land until Phase 7. Wiring this
agent to a browser MCP domain today would mean granting a scope for a
server that isn't registered - which the gateway already turns into a
loud `ToolExecutionError` (never a silent no-op, §0.2), not a security
hole, but there's no reason to declare a scope for a capability that can't
exist yet. This agent is deliberately search-only until Phase 7 adds the
browser server; extending `research()` to also drive browser automation is
a one-line addition at that point (§3's whole point - "write one more MCP
server", not "modify every agent that might need it").
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from jarvis.agents.base import Agent
from jarvis.security.permission_broker import Scope

if TYPE_CHECKING:
    from jarvis.reports.research_report import ReportResult

logger = logging.getLogger("jarvis.agents.research")


@dataclass
class ResearchResult:
    query: str
    sources: list[dict[str, Any]]
    errors: list[str] = field(default_factory=list)


@dataclass
class ResearchAgent(Agent):
    def __post_init__(self) -> None:
        # Search has no directory-style scoping - "*" is the correct grant
        # here (unlike filesystem/shell, where "*" would be a red flag).
        self.grant(Scope("search", "query", "*"))

    async def search(self, query: str, count: int = 5) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], await self.gateway.call(
            self.agent_id, domain="search", action="query", resource=query, count=count
        ))

    async def research(self, queries: list[str], count: int = 5) -> ResearchResult:
        """Multi-source synthesis (§5 table): runs every query, keeps going
        even if one fails (never let one bad sub-query cancel the batch),
        dedupes by URL, and surfaces failures explicitly rather than just
        silently returning fewer sources (§0.2)."""
        sources: list[dict[str, Any]] = []
        errors: list[str] = []
        seen_urls: set[str] = set()

        for query in queries:
            try:
                results = await self.search(query, count=count)
            except Exception as exc:
                logger.warning("research sub-query failed query=%r error=%s", query, exc)
                errors.append(f"{query!r}: {exc}")
                continue
            for item in results:
                url = item.get("url")
                if url and url in seen_urls:
                    continue
                if url:
                    seen_urls.add(url)
                sources.append(item)

        if not sources and errors:
            logger.error(
                "research produced zero sources across %d quer(y/ies), all failed: %s",
                len(queries),
                errors,
            )

        return ResearchResult(query="; ".join(queries), sources=sources, errors=errors)

    async def research_and_report(
        self,
        queries: list[str],
        *,
        title: str,
        output_dir: str | Path,
        count: int = 5,
        fmt: str = "markdown",
    ) -> "ReportResult":
        """Phase 13 (§21): runs `research()` then renders the result to a
        standalone saved report via `jarvis.reports.research_report`. Kept
        as a thin pass-through here (not new retrieval logic) so the
        rendering layer stays independently testable and reusable outside
        an agent (e.g. re-rendering a previously-produced `ResearchResult`).
        """
        from jarvis.reports.research_report import render_research_report

        result = await self.research(queries, count=count)
        return render_research_report(result, title=title, output_dir=output_dir, fmt=fmt)
