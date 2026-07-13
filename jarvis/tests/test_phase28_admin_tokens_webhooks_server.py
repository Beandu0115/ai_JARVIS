"""
Phase 28 (§25) - contract tests for the api_tokens / webhooks MCP servers,
through the real gateway/broker (§15.1 layer 2), same triad bar every MCP
server in this codebase is held to: in-scope success, out-of-scope
rejection, forced-failure typed error.
"""
from __future__ import annotations

import pytest

from jarvis.mcp.gateway.gateway import MCPGateway, ToolExecutionError
from jarvis.mcp.servers.admin_tokens_webhooks_server import (
    APITokensManagementError,
    APITokensMCPServer,
    WebhooksManagementError,
    WebhooksMCPServer,
)
from jarvis.notifications.webhooks import WebhookRegistry
from jarvis.security.api_tokens import APITokenStore
from jarvis.security.permission_broker import PermissionBroker, PermissionDenied, Scope


def _build(tmp_path):
    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    token_store = APITokenStore(path=tmp_path / "tokens.json")
    webhook_registry = WebhookRegistry(path=tmp_path / "webhooks.json")
    gateway.register_server(APITokensMCPServer(token_store))
    gateway.register_server(WebhooksMCPServer(webhook_registry))
    return gateway, broker, token_store, webhook_registry


@pytest.mark.asyncio
async def test_contract_in_scope_success_api_tokens(tmp_path):
    gateway, broker, *_ = _build(tmp_path)
    broker.grant("agent.system", Scope("api_tokens", "create", "*"))

    result = await gateway.call(
        "agent.system", domain="api_tokens", action="create", resource="*",
        name="ci-bot", domains=["filesystem"],
    )
    assert result["name"] == "ci-bot"
    assert result["raw_token"].startswith("jarvis_at_")


@pytest.mark.asyncio
async def test_contract_out_of_scope_rejection_api_tokens(tmp_path):
    gateway, broker, *_ = _build(tmp_path)
    with pytest.raises(PermissionDenied):
        await gateway.call(
            "agent.system", domain="api_tokens", action="create", resource="*",
            name="ci-bot", domains=["filesystem"],
        )


@pytest.mark.asyncio
async def test_contract_forced_failure_typed_error_api_tokens(tmp_path):
    gateway, broker, *_ = _build(tmp_path)
    broker.grant("agent.system", Scope("api_tokens", "create", "*"))

    with pytest.raises(ToolExecutionError):
        # Missing required 'domains' - forces the server's own typed error,
        # surfaced through the gateway as ToolExecutionError, never a hang
        # or an empty success.
        await gateway.call(
            "agent.system", domain="api_tokens", action="create", resource="*", name="ci-bot"
        )


@pytest.mark.asyncio
async def test_contract_in_scope_success_webhooks(tmp_path):
    gateway, broker, *_ = _build(tmp_path)
    broker.grant("agent.system", Scope("webhooks", "create", "*"))

    result = await gateway.call(
        "agent.system", domain="webhooks", action="create", resource="https://example.com/hook",
        name="fs-hook", url="https://example.com/hook", domains=["filesystem"],
    )
    assert result["url"] == "https://example.com/hook"
    assert len(result["secret"]) > 20


@pytest.mark.asyncio
async def test_contract_out_of_scope_rejection_webhooks(tmp_path):
    gateway, broker, *_ = _build(tmp_path)
    with pytest.raises(PermissionDenied):
        await gateway.call(
            "agent.system", domain="webhooks", action="create", resource="https://example.com/hook",
            name="fs-hook", url="https://example.com/hook", domains=["filesystem"],
        )


@pytest.mark.asyncio
async def test_contract_forced_failure_typed_error_webhooks(tmp_path):
    gateway, broker, *_ = _build(tmp_path)
    broker.grant("agent.system", Scope("webhooks", "create", "*"))

    with pytest.raises(ToolExecutionError):
        await gateway.call(
            "agent.system", domain="webhooks", action="create", resource="https://example.com/hook",
            name="fs-hook", url="https://example.com/hook",  # missing 'domains'
        )


@pytest.mark.asyncio
async def test_revoke_then_list_reflects_revocation_through_gateway(tmp_path):
    gateway, broker, token_store, webhook_registry = _build(tmp_path)
    broker.grant("agent.system", Scope("api_tokens", "create", "*"))
    broker.grant("agent.system", Scope("api_tokens", "revoke", "*"))
    broker.grant("agent.system", Scope("api_tokens", "list", "*"))

    created = await gateway.call(
        "agent.system", domain="api_tokens", action="create", resource="*",
        name="ci-bot", domains=["filesystem"],
    )
    await gateway.call(
        "agent.system", domain="api_tokens", action="revoke", resource=created["token_id"]
    )
    listing = await gateway.call("agent.system", domain="api_tokens", action="list", resource="*")
    assert listing[0]["revoked"] is True


@pytest.mark.asyncio
async def test_unknown_action_raises_typed_management_error_directly(tmp_path):
    token_store = APITokenStore(path=tmp_path / "tokens.json")
    server = APITokensMCPServer(token_store)
    with pytest.raises(APITokensManagementError):
        await server.call("bogus_action", "*")


@pytest.mark.asyncio
async def test_unknown_action_raises_typed_management_error_directly_webhooks(tmp_path):
    webhook_registry = WebhookRegistry(path=tmp_path / "webhooks.json")
    server = WebhooksMCPServer(webhook_registry)
    with pytest.raises(WebhooksManagementError):
        await server.call("bogus_action", "*")
