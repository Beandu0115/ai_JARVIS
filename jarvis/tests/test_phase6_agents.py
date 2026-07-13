"""
Phase 6 (Master Prompt §5, §13): Planner, Coding, Research, Analysis
agents.

The Coding Agent's tests here assume `test_phase6_shell_sandbox.py` is
already green (§0.7) - this file only exercises the agent-level wrapper
around an already-proven sandbox, not the sandbox itself.
"""
from __future__ import annotations

import pytest

from jarvis.agents.analysis import AnalysisAgent
from jarvis.agents.coding import CodingAgent
from jarvis.agents.planner import PlannerAgent, TaskStatus
from jarvis.agents.research import ResearchAgent
from jarvis.mcp.gateway.gateway import MCPGateway, ToolExecutionError
from jarvis.mcp.servers.filesystem_server import FilesystemMCPServer
from jarvis.mcp.servers.search_server import SearchMCPServer
from jarvis.mcp.servers.shell_server import SandboxedShellExecutor, ShellMCPServer
from jarvis.security.permission_broker import PermissionBroker, PermissionDenied, Scope


# ---------------------------------------------------------------------------
# Coding Agent
# ---------------------------------------------------------------------------


def _gateway_with_fs_and_shell(project_dir: str) -> tuple[MCPGateway, PermissionBroker]:
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(FilesystemMCPServer(allowed_roots=[project_dir]))
    gateway.register_server(ShellMCPServer(SandboxedShellExecutor(project_root=project_dir)))
    return gateway, broker


@pytest.mark.asyncio
async def test_coding_agent_declares_its_own_scopes_up_front(tmp_path):
    project_dir = str(tmp_path)
    gateway, broker = _gateway_with_fs_and_shell(project_dir)

    agent = CodingAgent(
        agent_id="agent.coding", gateway=gateway, broker=broker, project_dir=project_dir
    )

    # §5: scopes are declared at construction, not lazily on first use.
    assert broker.check(agent.agent_id, Scope("filesystem", "write", project_dir))
    assert broker.check(agent.agent_id, Scope("shell", "run", project_dir))
    # §10.1: no blanket access, even for its own agent.
    assert not broker.check(agent.agent_id, Scope("filesystem", "write", "/etc"))


@pytest.mark.asyncio
async def test_coding_agent_writes_and_reads_a_file(tmp_path):
    project_dir = str(tmp_path)
    gateway, broker = _gateway_with_fs_and_shell(project_dir)
    agent = CodingAgent(
        agent_id="agent.coding", gateway=gateway, broker=broker, project_dir=project_dir
    )

    target = str(tmp_path / "module.py")
    await agent.write_file(target, "def add(a, b):\n    return a + b\n")
    content = await agent.read_file(target)
    assert "def add" in content


@pytest.mark.asyncio
async def test_coding_agent_runs_tests_and_surfaces_real_failure(tmp_path):
    project_dir = str(tmp_path)
    gateway, broker = _gateway_with_fs_and_shell(project_dir)
    agent = CodingAgent(
        agent_id="agent.coding", gateway=gateway, broker=broker, project_dir=project_dir
    )

    # A real, deliberately failing assertion via `python3` (in the shell
    # allowlist) - the agent must surface the real nonzero exit, not raise
    # or silently report success (§0.2).
    result = await agent.run_command("python3 -c \"assert 1 == 2\"")
    assert result["returncode"] != 0
    assert "AssertionError" in result["stderr"]


@pytest.mark.asyncio
async def test_coding_agent_cannot_touch_files_outside_its_project_dir(tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    secret = other_dir / "secret.txt"
    secret.write_text("do not touch")

    gateway, broker = _gateway_with_fs_and_shell(str(project_dir))
    agent = CodingAgent(
        agent_id="agent.coding", gateway=gateway, broker=broker, project_dir=str(project_dir)
    )

    with pytest.raises(PermissionDenied):
        await agent.write_file(str(secret), "overwritten")
    assert secret.read_text() == "do not touch"


@pytest.mark.asyncio
async def test_coding_agent_disallowed_binary_surfaces_as_tool_error(tmp_path):
    project_dir = str(tmp_path)
    gateway, broker = _gateway_with_fs_and_shell(project_dir)
    agent = CodingAgent(
        agent_id="agent.coding", gateway=gateway, broker=broker, project_dir=project_dir
    )
    with pytest.raises(ToolExecutionError):
        await agent.run_command("curl https://example.com")


# ---------------------------------------------------------------------------
# Research Agent
# ---------------------------------------------------------------------------


class _FakeSearchProvider:
    """Test double standing in for BraveSearchProvider - no real network
    call, but the same failure/success shape as the real provider."""

    def __init__(self, results_by_query: dict[str, list], fail_queries: set[str] | None = None):
        self._results_by_query = results_by_query
        self._fail_queries = fail_queries or set()

    async def search(self, query: str, count: int = 5):
        if query in self._fail_queries:
            raise RuntimeError(f"search provider failed for {query!r}")
        return self._results_by_query.get(query, [])


def _make_search_result(title: str, url: str, snippet: str = ""):
    from jarvis.mcp.servers.search_server import SearchResult

    return SearchResult(title=title, url=url, snippet=snippet)


@pytest.mark.asyncio
async def test_research_agent_multi_source_dedupes_by_url():
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    provider = _FakeSearchProvider(
        {
            "python asyncio": [_make_search_result("Asyncio docs", "https://docs.python.org/asyncio")],
            "python coroutines": [
                _make_search_result("Asyncio docs", "https://docs.python.org/asyncio"),
                _make_search_result("Coroutines", "https://example.com/coroutines"),
            ],
        }
    )
    gateway.register_server(SearchMCPServer(provider))

    agent = ResearchAgent(agent_id="agent.research", gateway=gateway, broker=broker)
    result = await agent.research(["python asyncio", "python coroutines"])

    urls = [s["url"] for s in result.sources]
    assert urls.count("https://docs.python.org/asyncio") == 1
    assert "https://example.com/coroutines" in urls
    assert result.errors == []


@pytest.mark.asyncio
async def test_research_agent_one_failed_subquery_does_not_cancel_the_others():
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    provider = _FakeSearchProvider(
        {"good query": [_make_search_result("Good", "https://good.example.com")]},
        fail_queries={"bad query"},
    )
    gateway.register_server(SearchMCPServer(provider))

    agent = ResearchAgent(agent_id="agent.research", gateway=gateway, broker=broker)
    result = await agent.research(["bad query", "good query"])

    assert len(result.sources) == 1
    assert result.sources[0]["url"] == "https://good.example.com"
    assert len(result.errors) == 1
    assert "bad query" in result.errors[0]


@pytest.mark.asyncio
async def test_research_agent_has_no_filesystem_or_shell_access():
    """§5 table: Research Agent's MCP servers are search + browser only."""
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(SearchMCPServer(_FakeSearchProvider({})))
    agent = ResearchAgent(agent_id="agent.research", gateway=gateway, broker=broker)

    assert not broker.check(agent.agent_id, Scope("filesystem", "read", "/"))
    assert not broker.check(agent.agent_id, Scope("shell", "run", "/"))


# ---------------------------------------------------------------------------
# Analysis Agent
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_analysis_agent_ingests_a_file_and_answers_a_query(tmp_path):
    doc = tmp_path / "notes.md"
    doc.write_text(
        "# Project Notes\n\nThe circuit breaker trips after three consecutive failures "
        "and short-circuits further calls until the reset timeout elapses."
    )

    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(FilesystemMCPServer(allowed_roots=[str(tmp_path)]))

    agent = AnalysisAgent(
        agent_id="agent.analysis", gateway=gateway, broker=broker, data_dir=str(tmp_path)
    )

    chunk_count = await agent.ingest_file(str(doc))
    assert chunk_count > 0

    results = agent.query("circuit breaker consecutive failures")
    assert len(results) > 0
    assert any("circuit breaker" in r.text.lower() for r in results)


@pytest.mark.asyncio
async def test_analysis_agent_is_never_granted_write_access(tmp_path):
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(FilesystemMCPServer(allowed_roots=[str(tmp_path)]))
    agent = AnalysisAgent(
        agent_id="agent.analysis", gateway=gateway, broker=broker, data_dir=str(tmp_path)
    )

    assert broker.check(agent.agent_id, Scope("filesystem", "read", str(tmp_path)))
    assert not broker.check(agent.agent_id, Scope("filesystem", "write", str(tmp_path)))


@pytest.mark.asyncio
async def test_analysis_agent_cannot_read_outside_its_data_dir(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("private")

    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(FilesystemMCPServer(allowed_roots=[str(data_dir), str(tmp_path)]))
    agent = AnalysisAgent(
        agent_id="agent.analysis", gateway=gateway, broker=broker, data_dir=str(data_dir)
    )

    with pytest.raises(PermissionDenied):
        await agent.ingest_file(str(outside))


# ---------------------------------------------------------------------------
# Planner Agent
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_planner_delegates_to_registered_capabilities_concurrently():
    planner = PlannerAgent()
    calls: list[str] = []

    async def cap_a(payload):
        calls.append("a")
        return payload["x"] + 1

    async def cap_b(payload):
        calls.append("b")
        return payload["x"] * 2

    planner.register_capability("agent.a.do", cap_a)
    planner.register_capability("agent.b.do", cap_b)

    tasks = planner.decompose(
        [
            {"capability": "agent.a.do", "payload": {"x": 1}},
            {"capability": "agent.b.do", "payload": {"x": 5}},
        ]
    )
    await planner.run(tasks)
    merged = planner.merge_results(tasks)

    assert len(merged["completed"]) == 2
    assert len(merged["failed"]) == 0
    results = {t.capability: t.result for t in merged["completed"]}
    assert results["agent.a.do"] == 2
    assert results["agent.b.do"] == 10
    assert set(calls) == {"a", "b"}


@pytest.mark.asyncio
async def test_planner_unknown_capability_fails_visibly_without_cancelling_batch():
    planner = PlannerAgent()

    async def cap_ok(payload):
        return "ok"

    planner.register_capability("agent.ok.do", cap_ok)

    tasks = planner.decompose(
        [
            {"capability": "agent.ok.do", "payload": {}},
            {"capability": "agent.nonexistent.do", "payload": {}},
        ]
    )
    await planner.run(tasks)
    merged = planner.merge_results(tasks)

    assert len(merged["completed"]) == 1
    assert len(merged["failed"]) == 1
    assert merged["failed"][0].status == TaskStatus.FAILED
    assert "agent.nonexistent.do" in merged["failed"][0].error


@pytest.mark.asyncio
async def test_planner_one_subtask_exception_does_not_take_down_the_batch():
    planner = PlannerAgent()

    async def cap_raises(payload):
        raise RuntimeError("boom")

    async def cap_ok(payload):
        return "fine"

    planner.register_capability("agent.bad.do", cap_raises)
    planner.register_capability("agent.ok.do", cap_ok)

    tasks = planner.decompose(
        [
            {"capability": "agent.bad.do", "payload": {}},
            {"capability": "agent.ok.do", "payload": {}},
        ]
    )
    await planner.run(tasks)
    merged = planner.merge_results(tasks)

    assert merged["completed"][0].result == "fine"
    assert "boom" in merged["failed"][0].error


@pytest.mark.asyncio
async def test_planner_end_to_end_delegates_to_real_coding_and_research_agents(tmp_path):
    """Integration smoke test: the Planner delegating to real,
    permission-scoped Coding and Research agents (not just fake
    capabilities), proving the full Phase 6 chain wires together."""
    project_dir = str(tmp_path)
    gateway, broker = _gateway_with_fs_and_shell(project_dir)
    gateway.register_server(
        SearchMCPServer(
            _FakeSearchProvider({"jarvis": [_make_search_result("Jarvis", "https://example.com/j")]})
        )
    )

    coding = CodingAgent(
        agent_id="agent.coding", gateway=gateway, broker=broker, project_dir=project_dir
    )
    research = ResearchAgent(agent_id="agent.research", gateway=gateway, broker=broker)

    planner = PlannerAgent()
    planner.register_capability(
        "coding.run", lambda payload: coding.run_command(payload["command"])
    )
    planner.register_capability(
        "research.search", lambda payload: research.research(payload["queries"])
    )

    tasks = planner.decompose(
        [
            {"capability": "coding.run", "payload": {"command": "echo building"}},
            {"capability": "research.search", "payload": {"queries": ["jarvis"]}},
        ]
    )
    await planner.run(tasks)
    merged = planner.merge_results(tasks)

    assert len(merged["completed"]) == 2
    assert len(merged["failed"]) == 0
