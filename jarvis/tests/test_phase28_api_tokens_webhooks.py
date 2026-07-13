"""
Phase 28 (Master Prompt §28) - API tokens & webhooks (admin-gated, scoped, revocable).
"""
from __future__ import annotations

import asyncio

import pytest

from jarvis.mcp.gateway.gateway import MCPGateway
from jarvis.notifications.webhooks import (
    WebhookDispatcher,
    WebhookNotFoundError,
    WebhookRegistry,
    WebhookStoreCorruptedError,
    sign_payload,
)
from jarvis.security.api_tokens import (
    APITokenDomainDeniedError,
    APITokenNotFoundError,
    APITokenStore,
    APITokenStoreCorruptedError,
    InvalidAPITokenError,
    token_agent_id,
)
from jarvis.security.permission_broker import (
    ADMIN_ONLY_DOMAINS,
    AdminPrivilegeRequiredError,
    PermissionBroker,
    Scope,
)


class _FakeUser:
    def __init__(self, user_id: str, is_admin: bool):
        self.user_id = user_id
        self.is_admin = is_admin


# ---------------------------------------------------------------------------
# API tokens
# ---------------------------------------------------------------------------


def test_api_tokens_and_webhooks_are_admin_only_domains():
    # Locks in the precedent `permission_broker.py` already documents for
    # this phase - regression guard against it quietly being removed.
    assert "api_tokens" in ADMIN_ONLY_DOMAINS
    assert "webhooks" in ADMIN_ONLY_DOMAINS


def test_create_token_returns_record_and_raw_token_once(tmp_path):
    store = APITokenStore(path=tmp_path / "tokens.json")
    record, raw = store.create_token(name="ci-bot", domains=["filesystem"], created_by_user_id="u1")
    assert raw.startswith("jarvis_at_")
    assert record.token_hash != raw  # never stored in plaintext
    assert record.domains == ("filesystem",)


def test_create_token_requires_at_least_one_domain(tmp_path):
    store = APITokenStore(path=tmp_path / "tokens.json")
    with pytest.raises(ValueError):
        store.create_token(name="no-domains", domains=[], created_by_user_id="u1")


def test_authenticate_accepts_a_live_token_and_rejects_garbage(tmp_path):
    store = APITokenStore(path=tmp_path / "tokens.json")
    record, raw = store.create_token(name="ci-bot", domains=["filesystem"], created_by_user_id="u1")

    authenticated = store.authenticate(raw)
    assert authenticated.token_id == record.token_id

    with pytest.raises(InvalidAPITokenError):
        store.authenticate("jarvis_at_totally-not-a-real-token")


def test_revoked_token_is_rejected_on_the_very_next_call(tmp_path):
    """§28's Definition of Done: no grace-period bug - a revoke made
    mid-session is honored on the *next* call, not just future ones."""
    store = APITokenStore(path=tmp_path / "tokens.json")
    record, raw = store.create_token(name="ci-bot", domains=["filesystem"], created_by_user_id="u1")

    # First call succeeds - the token is genuinely live.
    assert store.authenticate(raw).token_id == record.token_id

    store.revoke(record.token_id)

    # The very next call with the same raw token must fail, immediately.
    with pytest.raises(InvalidAPITokenError):
        store.authenticate(raw)


def test_token_scoped_to_one_domain_is_denied_on_a_different_domain(tmp_path):
    store = APITokenStore(path=tmp_path / "tokens.json")
    record, raw = store.create_token(name="ci-bot", domains=["filesystem"], created_by_user_id="u1")
    token = store.authenticate(raw)

    store.check_domain(token, "filesystem")  # in-scope - does not raise

    with pytest.raises(APITokenDomainDeniedError):
        store.check_domain(token, "shell")


def test_get_and_revoke_unknown_token_raises_typed_error(tmp_path):
    store = APITokenStore(path=tmp_path / "tokens.json")
    with pytest.raises(APITokenNotFoundError):
        store.get("does-not-exist")
    with pytest.raises(APITokenNotFoundError):
        store.revoke("does-not-exist")


def test_token_agent_id_is_stable_and_namespaced():
    assert token_agent_id("abc123") == "api_token.abc123"


def test_token_store_persists_across_restart_via_atomic_write(tmp_path):
    path = tmp_path / "tokens.json"
    store = APITokenStore(path=path)
    record, raw = store.create_token(name="ci-bot", domains=["filesystem"], created_by_user_id="u1")
    store.revoke(record.token_id)

    reloaded = APITokenStore(path=path)
    reloaded_record = reloaded.get(record.token_id)
    assert reloaded_record.revoked is True
    assert reloaded_record.domains == ("filesystem",)
    # A restart never regenerates or loses the ability to reject the old
    # raw token - the persisted revoke sticks.
    with pytest.raises(InvalidAPITokenError):
        reloaded.authenticate(raw)


def test_token_store_recovers_from_corrupted_primary_via_backup(tmp_path):
    path = tmp_path / "tokens.json"
    store = APITokenStore(path=path)
    record1, _raw1 = store.create_token(name="ci-bot", domains=["filesystem"], created_by_user_id="u1")
    # A second save rotates the *previous* good file to `.bak` before
    # writing the new one - so `.bak` holds the state as of the first
    # save (record1 only), same one-write-behind semantics `UserStore`'s
    # backup already has.
    store.create_token(name="second", domains=["shell"], created_by_user_id="u1")

    path.write_text("{not valid json", encoding="utf-8")

    reloaded = APITokenStore(path=path)
    assert reloaded.get(record1.token_id).name == "ci-bot"


def test_token_store_raises_when_both_primary_and_backup_are_unreadable(tmp_path):
    path = tmp_path / "tokens.json"
    path.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(APITokenStoreCorruptedError):
        APITokenStore(path=path)


def test_enforce_for_user_denies_non_admin_creating_api_tokens():
    broker = PermissionBroker()
    broker.grant("agent.system", Scope("api_tokens", "manage", "*"))
    non_admin = _FakeUser("u1", is_admin=False)
    with pytest.raises(AdminPrivilegeRequiredError):
        broker.enforce_for_user(
            user=non_admin, agent_id="agent.system", requested=Scope("api_tokens", "manage", "*")
        )


def test_enforce_for_user_allows_admin_managing_api_tokens_and_webhooks():
    broker = PermissionBroker()
    broker.grant("agent.system", Scope("api_tokens", "manage", "*"))
    broker.grant("agent.system", Scope("webhooks", "manage", "*"))
    admin = _FakeUser("u1", is_admin=True)
    # Neither call raises.
    broker.enforce_for_user(user=admin, agent_id="agent.system", requested=Scope("api_tokens", "manage", "*"))
    broker.enforce_for_user(user=admin, agent_id="agent.system", requested=Scope("webhooks", "manage", "*"))


# ---------------------------------------------------------------------------
# Webhooks
# ---------------------------------------------------------------------------


class _FakeWebhookTransport:
    def __init__(self, fail_urls: set[str] | None = None):
        self.calls: list[tuple[str, dict, bytes]] = []
        self._fail_urls = fail_urls or set()

    async def post(self, url, *, headers, content):
        self.calls.append((url, headers, content))
        if url in self._fail_urls:
            raise ConnectionError(f"simulated failure delivering to {url}")
        return {"status": 200}


def test_create_webhook_requires_at_least_one_domain(tmp_path):
    registry = WebhookRegistry(path=tmp_path / "webhooks.json")
    with pytest.raises(ValueError):
        registry.create_webhook(name="x", url="https://example.com/hook", domains=[], created_by_user_id="u1")


def test_active_for_domain_excludes_revoked_and_non_matching(tmp_path):
    registry = WebhookRegistry(path=tmp_path / "webhooks.json")
    hook_a = registry.create_webhook(
        name="fs-hook", url="https://example.com/a", domains=["filesystem"], created_by_user_id="u1"
    )
    registry.create_webhook(
        name="shell-hook", url="https://example.com/b", domains=["shell"], created_by_user_id="u1"
    )

    active = registry.active_for_domain("filesystem")
    assert [w.webhook_id for w in active] == [hook_a.webhook_id]

    registry.revoke(hook_a.webhook_id)
    assert registry.active_for_domain("filesystem") == []


def test_get_and_revoke_unknown_webhook_raises_typed_error(tmp_path):
    registry = WebhookRegistry(path=tmp_path / "webhooks.json")
    with pytest.raises(WebhookNotFoundError):
        registry.get("nope")
    with pytest.raises(WebhookNotFoundError):
        registry.revoke("nope")


def test_webhook_store_persists_across_restart(tmp_path):
    path = tmp_path / "webhooks.json"
    registry = WebhookRegistry(path=path)
    hook = registry.create_webhook(
        name="fs-hook", url="https://example.com/a", domains=["filesystem"], created_by_user_id="u1"
    )
    reloaded = WebhookRegistry(path=path)
    assert reloaded.get(hook.webhook_id).url == "https://example.com/a"


def test_webhook_store_raises_when_both_copies_unreadable(tmp_path):
    path = tmp_path / "webhooks.json"
    path.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(WebhookStoreCorruptedError):
        WebhookRegistry(path=path)


def test_signature_is_deterministic_hmac_sha256():
    body = b'{"hello":"world"}'
    sig1 = sign_payload("secret-1", body)
    sig2 = sign_payload("secret-1", body)
    sig_other_secret = sign_payload("secret-2", body)
    assert sig1 == sig2
    assert sig1 != sig_other_secret
    assert len(sig1) == 64  # hex-encoded sha256


@pytest.mark.asyncio
async def test_gateway_call_fans_out_to_matching_webhook_and_logs_delivery(tmp_path):
    """End-to-end: a real MCP call through the gateway triggers a webhook
    delivery, and that delivery is recorded in the *same* call_log."""

    class DummyFilesystemServer:
        domain = "filesystem"

        async def call(self, action, resource, **kwargs):
            return {"ok": True}

    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(DummyFilesystemServer())
    broker.grant("agent.system", Scope("filesystem", "read", "*"))

    registry = WebhookRegistry(path=tmp_path / "webhooks.json")
    registry.create_webhook(
        name="fs-hook", url="https://example.com/a", domains=["filesystem"], created_by_user_id="u1"
    )
    transport = _FakeWebhookTransport()
    dispatcher = WebhookDispatcher(registry, gateway, transport=transport)
    gateway.register_post_call_hook(dispatcher.on_call)

    await gateway.call("agent.system", domain="filesystem", action="read", resource="*")

    # Give the fire-and-forget delivery task a beat to complete.
    await asyncio.sleep(0.05)

    assert len(transport.calls) == 1
    url, headers, body = transport.calls[0]
    assert url == "https://example.com/a"
    assert headers["X-Jarvis-Signature"].startswith("sha256=")

    delivery_records = [r for r in gateway.call_log() if r.domain == "webhooks"]
    assert len(delivery_records) == 1
    assert delivery_records[0].allowed is True
    assert delivery_records[0].error is None


@pytest.mark.asyncio
async def test_one_webhook_failing_never_blocks_another_and_is_logged_as_typed_error(tmp_path):
    class DummyFilesystemServer:
        domain = "filesystem"

        async def call(self, action, resource, **kwargs):
            return {"ok": True}

    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(DummyFilesystemServer())
    broker.grant("agent.system", Scope("filesystem", "read", "*"))

    registry = WebhookRegistry(path=tmp_path / "webhooks.json")
    registry.create_webhook(
        name="good-hook", url="https://good.example.com/hook", domains=["filesystem"], created_by_user_id="u1"
    )
    registry.create_webhook(
        name="bad-hook", url="https://bad.example.com/hook", domains=["filesystem"], created_by_user_id="u1"
    )
    transport = _FakeWebhookTransport(fail_urls={"https://bad.example.com/hook"})
    dispatcher = WebhookDispatcher(registry, gateway, transport=transport)
    gateway.register_post_call_hook(dispatcher.on_call)

    await gateway.call("agent.system", domain="filesystem", action="read", resource="*")
    await asyncio.sleep(0.05)

    assert {c[0] for c in transport.calls} == {"https://good.example.com/hook", "https://bad.example.com/hook"}

    delivery_records = {r.resource: r for r in gateway.call_log() if r.domain == "webhooks"}
    assert delivery_records["https://good.example.com/hook"].error is None
    assert delivery_records["https://bad.example.com/hook"].error is not None


@pytest.mark.asyncio
async def test_revoked_webhook_receives_no_further_deliveries_immediately(tmp_path):
    class DummyFilesystemServer:
        domain = "filesystem"

        async def call(self, action, resource, **kwargs):
            return {"ok": True}

    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(DummyFilesystemServer())
    broker.grant("agent.system", Scope("filesystem", "read", "*"))

    registry = WebhookRegistry(path=tmp_path / "webhooks.json")
    hook = registry.create_webhook(
        name="fs-hook", url="https://example.com/a", domains=["filesystem"], created_by_user_id="u1"
    )
    transport = _FakeWebhookTransport()
    dispatcher = WebhookDispatcher(registry, gateway, transport=transport)
    gateway.register_post_call_hook(dispatcher.on_call)

    registry.revoke(hook.webhook_id)

    await gateway.call("agent.system", domain="filesystem", action="read", resource="*")
    await asyncio.sleep(0.05)

    assert transport.calls == []


@pytest.mark.asyncio
async def test_webhook_never_fires_for_a_denied_call():
    class DummyFilesystemServer:
        domain = "filesystem"

        async def call(self, action, resource, **kwargs):
            return {"ok": True}

    broker = PermissionBroker()
    gateway = MCPGateway(broker)
    gateway.register_server(DummyFilesystemServer())
    # No grant issued - the call will be denied before it ever reaches the
    # server, and therefore before any hook fires.

    from jarvis.security.permission_broker import PermissionDenied

    calls_seen: list[str] = []

    def spy_hook(record):
        calls_seen.append(record.domain)

    gateway.register_post_call_hook(spy_hook)

    with pytest.raises(PermissionDenied):
        await gateway.call("agent.system", domain="filesystem", action="read", resource="*")

    assert calls_seen == []
