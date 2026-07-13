"""
Phase 13 (Master Prompt §21): Deep-Research report pipeline.

Same discipline as every other module here: a report may only ever cite a
source that was actually retrieved (§0.2 applied to citations). These
tests assert that directly - by constructing a `ResearchResult` with a
known, closed set of sources and checking the rendered file never
contains anything beyond it - and that failures (bad format, unwritable
directory) raise a typed `ReportGenerationError` rather than silently
skipping the save.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from jarvis.agents.research import ResearchAgent, ResearchResult
from jarvis.mcp.gateway.gateway import MCPGateway
from jarvis.mcp.servers.search_server import SearchMCPServer, SearchResult
from jarvis.reports.research_report import ReportGenerationError, render_research_report
from jarvis.security.permission_broker import PermissionBroker


class _FakeSearchProvider:
    def __init__(self, results_by_query: dict[str, list[SearchResult]]):
        self._results_by_query = results_by_query

    async def search(self, query: str, count: int = 5):
        return self._results_by_query.get(query, [])


def _result_with_two_sources() -> ResearchResult:
    return ResearchResult(
        query="python asyncio",
        sources=[
            {"title": "Asyncio docs", "url": "https://docs.python.org/asyncio", "snippet": "Official docs."},
            {"title": "Real Python asyncio", "url": "https://realpython.com/asyncio", "snippet": "A guide."},
        ],
        errors=[],
    )


# ---------------------------------------------------------------------------
# Rendering-layer unit tests
# ---------------------------------------------------------------------------


def test_markdown_report_cites_only_retrieved_sources(tmp_path: Path):
    result = _result_with_two_sources()
    report = render_research_report(result, title="Asyncio Research", output_dir=tmp_path)

    assert report.path.exists()
    assert report.source_count == 2
    content = report.path.read_text(encoding="utf-8")
    assert "docs.python.org/asyncio" in content
    assert "realpython.com/asyncio" in content
    # Never fabricates a third source that was never retrieved (§0.2).
    assert "example.com/never-retrieved" not in content


def test_html_report_renders_sources_and_escapes_html():
    result = ResearchResult(
        query="<script>alert(1)</script>",
        sources=[{"title": "A <b>title</b>", "url": "https://example.com", "snippet": "ok"}],
        errors=[],
    )
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        report = render_research_report(result, title="XSS check", output_dir=d, fmt="html")
        content = report.path.read_text(encoding="utf-8")
        assert "<script>alert(1)</script>" not in content
        assert "&lt;script&gt;" in content


def test_report_with_zero_sources_is_still_a_valid_report_not_a_crash(tmp_path: Path):
    result = ResearchResult(query="obscure topic", sources=[], errors=["'obscure topic': provider down"])
    report = render_research_report(result, title="Obscure Topic", output_dir=tmp_path)
    content = report.path.read_text(encoding="utf-8")
    assert "No sources were retrieved" in content
    assert "provider down" in content
    assert report.source_count == 0
    assert report.error_count == 1


def test_unsupported_format_raises_typed_error_not_silent_skip(tmp_path: Path):
    result = _result_with_two_sources()
    with pytest.raises(ReportGenerationError):
        render_research_report(result, title="Bad format", output_dir=tmp_path, fmt="pdf")


def test_unwritable_output_dir_raises_report_generation_error(tmp_path: Path):
    # A file where a directory is expected forces a real OSError on mkdir().
    blocker = tmp_path / "blocked"
    blocker.write_text("i am a file, not a directory")
    result = _result_with_two_sources()
    with pytest.raises(ReportGenerationError):
        render_research_report(result, title="x", output_dir=blocker / "reports")


# ---------------------------------------------------------------------------
# End-to-end: real ResearchAgent -> real report on disk
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_research_and_report_end_to_end(tmp_path: Path):
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    provider = _FakeSearchProvider(
        {
            "rust ownership": [
                SearchResult(title="Ownership - The Rust Book", url="https://doc.rust-lang.org/ownership", snippet="explains borrowing"),
            ],
        }
    )
    gateway.register_server(SearchMCPServer(provider))
    agent = ResearchAgent(agent_id="agent.research", gateway=gateway, broker=broker)

    report = await agent.research_and_report(
        ["rust ownership"], title="Rust Ownership Report", output_dir=tmp_path
    )

    assert report.path.exists()
    content = report.path.read_text(encoding="utf-8")
    assert "doc.rust-lang.org/ownership" in content
    assert report.source_count == 1
