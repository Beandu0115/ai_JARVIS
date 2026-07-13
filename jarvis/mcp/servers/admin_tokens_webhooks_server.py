"""
API token / webhook management MCP servers (Master Prompt Phase 28, §25).

Wraps `APITokenStore` / `WebhookRegistry` (§25) as ordinary MCP servers so
"create/list/revoke a token or webhook" goes through the exact same
gateway/broker path every other real-world-effecting action in this
codebase does (§10.1) — never a second, ad hoc admin API living outside
MCPGateway. `api_tokens` and `webhooks` are already listed in
`permission_broker.ADMIN_ONLY_DOMAINS`, so `PermissionBroker.enforce_for_user`
rejects a non-admin caller before either server below is ever reached —
the human-privilege check happens at the same enforcement point as every
other admin-only domain, this module adds no second gate.
"""
from __future__ import annotations

from typing import Any

from jarvis.notifications.webhooks import WebhookNotFoundError, WebhookRegistry
from jarvis.security.api_tokens import APITokenNotFoundError, APITokenStore


class APITokensManagementError(Exception):
    """Raised for a request this server cannot honor - an unsupported
    action or a missing required field. Never a silent no-op (§0.2)."""


class APITokensMCPServer:
    domain = "api_tokens"

    def __init__(self, store: APITokenStore):
        self._store = store

    async def call(self, action: str, resource: str, agent_id: str = "", **kwargs: Any) -> Any:
        if action == "create":
            name = kwargs.get("name")
            domains = kwargs.get("domains")
            created_by_user_id = kwargs.get("created_by_user_id", agent_id)
            if not name or not domains:
                raise APITokensManagementError("action 'create' requires 'name' and 'domains'")
            record, raw_token = self._store.create_token(
                name=name, domains=list(domains), created_by_user_id=created_by_user_id
            )
            # `raw_token` is returned exactly once here - the store itself
            # never persists or re-exposes it (§25's one-time-reveal shape).
            return {
                "token_id": record.token_id,
                "name": record.name,
                "domains": list(record.domains),
                "raw_token": raw_token,
            }

        if action == "list":
            return [
                {
                    "token_id": t.token_id,
                    "name": t.name,
                    "domains": list(t.domains),
                    "revoked": t.revoked,
                    "created_at": t.created_at,
                    "last_used_at": t.last_used_at,
                }
                for t in self._store.list_tokens()
            ]

        if action == "revoke":
            try:
                self._store.revoke(resource)
            except APITokenNotFoundError as exc:
                raise APITokensManagementError(str(exc)) from exc
            return {"revoked": resource}

        raise APITokensManagementError(
            f"unsupported api_tokens action '{action}' (known: create, list, revoke)"
        )


class WebhooksManagementError(Exception):
    """Raised for a request this server cannot honor. Never a silent no-op (§0.2)."""


class WebhooksMCPServer:
    domain = "webhooks"

    def __init__(self, registry: WebhookRegistry):
        self._registry = registry

    async def call(self, action: str, resource: str, agent_id: str = "", **kwargs: Any) -> Any:
        if action == "create":
            name = kwargs.get("name")
            url = kwargs.get("url", resource)
            domains = kwargs.get("domains")
            created_by_user_id = kwargs.get("created_by_user_id", agent_id)
            if not name or not url or not domains:
                raise WebhooksManagementError("action 'create' requires 'name', 'url', and 'domains'")
            webhook = self._registry.create_webhook(
                name=name, url=url, domains=list(domains), created_by_user_id=created_by_user_id
            )
            return {
                "webhook_id": webhook.webhook_id,
                "name": webhook.name,
                "url": webhook.url,
                "domains": list(webhook.domains),
                # The signing secret is returned once, at creation, same
                # one-time-reveal shape as an API token's raw value.
                "secret": webhook.secret,
            }

        if action == "list":
            return [
                {
                    "webhook_id": w.webhook_id,
                    "name": w.name,
                    "url": w.url,
                    "domains": list(w.domains),
                    "revoked": w.revoked,
                    "created_at": w.created_at,
                }
                for w in self._registry.list_webhooks()
            ]

        if action == "revoke":
            try:
                self._registry.revoke(resource)
            except WebhookNotFoundError as exc:
                raise WebhooksManagementError(str(exc)) from exc
            return {"revoked": resource}

        raise WebhooksManagementError(
            f"unsupported webhooks action '{action}' (known: create, list, revoke)"
        )
