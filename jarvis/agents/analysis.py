"""
Analysis Agent (Master Prompt §5, table row 4).

"Data/document/spreadsheet reasoning, summarization" - backed by an LLM +
MLM + RAG. RAG (§6) is an in-process backend, not an MCP server - it isn't
in the §3 MCP server list, so this agent holds a `RAGPipeline` directly,
same as Phase 3 intended ("the single entry point for the rest of the
system"). Reading source documents off disk still goes through the
filesystem MCP server, read-scoped only (§5 table: "Filesystem MCP
(read-scoped)") - this agent is never granted write access.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from jarvis.agents.base import Agent
from jarvis.rag.pipeline import RAGPipeline, RetrievedChunk
from jarvis.security.permission_broker import Scope


@dataclass
class AnalysisAgent(Agent):
    data_dir: str = ""
    rag: RAGPipeline = field(default_factory=RAGPipeline)

    def __post_init__(self) -> None:
        if not self.data_dir:
            raise ValueError("AnalysisAgent requires a data_dir to scope its read grant to")
        # Read-only, per the table - an Analysis Agent that could write
        # would be able to tamper with the documents it's meant to reason
        # about neutrally.
        self.grant(Scope("filesystem", "read", self.data_dir))

    async def ingest_file(self, path: str, ttl_s: float | None = None) -> int:
        """Reads `path` through the read-scoped filesystem MCP server and
        indexes it into the RAG pipeline. Returns the number of chunks
        produced (a real count, never silently zero on a read failure -
        `gateway.call` raises before this method could return anything)."""
        text = await self.gateway.call(
            self.agent_id, domain="filesystem", action="read", resource=path
        )
        chunks = self.rag.ingest_document(text, source=path, ttl_s=ttl_s)
        return len(chunks)

    def query(self, question: str, top_k: int = 5) -> list[RetrievedChunk]:
        """Synchronous - RAGPipeline itself does no I/O beyond in-memory/
        on-disk index lookups (§6), so there's no MCP call to await here."""
        return self.rag.query(question, top_k=top_k)
