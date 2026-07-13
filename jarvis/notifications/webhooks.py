"""
Outbound webhooks (Master Prompt Phase 28, §25).

Per-integration webhook subscriptions, gated behind Phase 20's admin
privilege (`webhooks` is already in `permission_broker.ADMIN_ONLY_DOMAINS`,
§10.1), each scoped to specific MCP domains — a webhook only fires for
activity in the domains it subscribed to, same domain-scope vocabulary
`PermissionBroker` already uses elsewhere (§10.1), reused rather than
invented fresh (§0.12). Individually revocable, and a revoked webhook
receives no further deliveries starting with the very next matching call
— checked fresh against live state on every delivery, never cached
(§0.2, same "no grace-period bug" bar as Phase 28's API tokens).

Delivery hooks into `MCPGateway.register_post_call_hook` (added in this
phase) rather than a second, webhook-specific place tool calls get
observed from — one call, one place calls are seen, whether the observer
is the audit log or a webhook. Every delivery attempt (success or
failure) is written back into the *same* `gateway.call_log()` via
`record_external_call` (domain=`"webhooks"`) so the dashboard's audit
view shows one unified history, not two (§28's Definition of Done: no
parallel logging path).

Payloads are HMAC-SHA256 signed with each webhook's own secret (a
`X-Jarvis-Signature` header, same shape as GitHub/Stripe webhook
verification) so a receiver can prove the delivery really came from this
install, never a spoofable plain POST.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets as _secrets_module
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger("jarvis.notifications.webhooks")


class WebhookStoreCorruptedError(Exception):
    """Both the primary and backup on-disk webhook snapshots are unusable."""


class WebhookNotFoundError(Exception):
    def __init__(self, webhook_id: str):
        self.webhook_id = webhook_id
        super().__init__(f"no such webhook: {webhook_id}")


@dataclass
class Webhook:
    webhook_id: str
    name: str
    url: str
    secret: str
    domains: tuple[str, ...]
    created_by_user_id: str
    created_at: float = field(default_factory=time.time)
    revoked: bool = False
    revoked_at: float | None = None

    def to_dict(self) -> dict:
        return {
            "webhook_id": self.webhook_id,
            "name": self.name,
            "url": self.url,
            "secret": self.secret,
            "domains": list(self.domains),
            "created_by_user_id": self.created_by_user_id,
            "created_at": self.created_at,
            "revoked": self.revoked,
            "revoked_at": self.revoked_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Webhook":
        return cls(
            webhook_id=data["webhook_id"],
            name=data["name"],
            url=data["url"],
            secret=data["secret"],
            domains=tuple(data.get("domains", [])),
            created_by_user_id=data.get("created_by_user_id", "<unknown>"),
            created_at=float(data.get("created_at", time.time())),
            revoked=bool(data.get("revoked", False)),
            revoked_at=data.get("revoked_at"),
        )


class WebhookRegistry:
    """CRUD + persistence for webhook subscriptions. Same atomic-write +
    rotating-`.bak` shape as `UserStore`/`APITokenStore` (§0.12)."""

    def __init__(self, *, path: str | Path) -> None:
        self._path = Path(path)
        self._backup_path = Path(str(path) + ".bak")
        self._webhooks: dict[str, Webhook] = {}
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            self._load_from(self._path)
            return
        except (json.JSONDecodeError, OSError, KeyError, ValueError) as exc:
            logger.warning("primary webhook store unreadable (%s); trying backup", exc)
        if self._backup_path.exists():
            try:
                self._load_from(self._backup_path)
                logger.warning("recovered webhook store from backup copy")
                return
            except (json.JSONDecodeError, OSError, KeyError, ValueError) as exc:
                raise WebhookStoreCorruptedError(
                    f"both primary and backup webhook store are unreadable: {exc}"
                ) from exc
        raise WebhookStoreCorruptedError(
            "primary webhook store is unreadable and no backup copy exists"
        )

    def _load_from(self, path: Path) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        self._webhooks = {
            entry["webhook_id"]: Webhook.from_dict(entry) for entry in data.get("webhooks", [])
        }

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._path.exists():
            self._backup_path.write_bytes(self._path.read_bytes())
        payload = json.dumps(
            {"webhooks": [w.to_dict() for w in self._webhooks.values()]}, indent=2
        )
        tmp_path = Path(str(self._path) + ".tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self._path)
        try:
            os.chmod(self._path, stat.S_IRUSR | stat.S_IWUSR)  # 0600 — holds signing secrets
        except OSError:
            logger.warning("could not restrict permissions on %s", self._path)

    def create_webhook(
        self, *, name: str, url: str, domains: list[str], created_by_user_id: str
    ) -> Webhook:
        if not domains:
            raise ValueError("a webhook must be scoped to at least one MCP domain")
        webhook = Webhook(
            webhook_id=_secrets_module.token_hex(12),
            name=name,
            url=url,
            secret=_secrets_module.token_urlsafe(32),
            domains=tuple(domains),
            created_by_user_id=created_by_user_id,
        )
        self._webhooks[webhook.webhook_id] = webhook
        self._save()
        logger.info(
            "webhook created id=%s name=%s domains=%s by=%s",
            webhook.webhook_id, name, domains, created_by_user_id,
        )
        return webhook

    def revoke(self, webhook_id: str) -> None:
        webhook = self.get(webhook_id)
        webhook.revoked = True
        webhook.revoked_at = time.time()
        self._save()
        logger.info("webhook revoked id=%s", webhook_id)

    def get(self, webhook_id: str) -> Webhook:
        try:
            return self._webhooks[webhook_id]
        except KeyError:
            raise WebhookNotFoundError(webhook_id) from None

    def list_webhooks(self) -> list[Webhook]:
        return list(self._webhooks.values())

    def active_for_domain(self, domain: str) -> list[Webhook]:
        """Live (non-revoked) webhooks scoped to `domain`, re-read from
        current state on every call — never a cached snapshot, so a
        revoke is honored on the very next matching event."""
        return [w for w in self._webhooks.values() if not w.revoked and domain in w.domains]


def sign_payload(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


class WebhookTransport(Protocol):
    async def post(self, url: str, *, headers: dict[str, str], content: bytes) -> Any: ...


class HttpxWebhookTransport:
    def __init__(self, timeout_s: float = 10.0):
        self._timeout_s = timeout_s

    async def post(self, url: str, *, headers: dict[str, str], content: bytes) -> Any:
        import httpx

        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.post(url, headers=headers, content=content)


class GatewayCallLog(Protocol):
    """Structural type matching the pieces of `MCPGateway` this module
    needs (`record_external_call` and its `ToolCallRecord` type) — kept
    minimal so this module never imports the security/gateway layers'
    full surface, one-way dependency (§0.12), same shape as
    `notifications/router.py`'s own `EmailMCPGateway` protocol."""

    def record_external_call(self, record: Any) -> None: ...


class WebhookDispatcher:
    """Fans an allowed gateway call out to every live webhook scoped to
    that call's domain. Registered as a gateway post-call hook (see
    `MCPGateway.register_post_call_hook`) — never a second place tool
    calls are observed from.

    A single webhook's delivery failure never blocks another webhook's
    delivery, and never raises back into the gateway's own call path
    (§0.2, same per-item isolation `NotificationRouter.notify` already
    uses) — this class's `on_call` is deliberately synchronous-looking
    (schedules a task) because `MCPGateway`'s post-call hooks are plain
    callables, not coroutines; the actual HTTP delivery runs as a
    fire-and-forget `asyncio` task so a slow/unreachable webhook receiver
    can never add latency to the tool call that triggered it.
    """

    def __init__(
        self,
        registry: WebhookRegistry,
        gateway: GatewayCallLog,
        transport: WebhookTransport | None = None,
    ) -> None:
        self._registry = registry
        self._gateway = gateway
        self._transport = transport or HttpxWebhookTransport()
        self._pending_tasks: set[Any] = set()

    def on_call(self, record: Any) -> None:
        """The post-call hook itself — called synchronously by
        `MCPGateway.call()` right after a successful call is logged.
        Schedules delivery as a background task rather than awaiting it
        inline (the gateway's hook call site is not async)."""
        import asyncio

        webhooks = self._registry.active_for_domain(record.domain)
        if not webhooks:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # No running loop (e.g. a sync test driving `call()` via
            # `asyncio.run` per-invocation) — deliver synchronously via a
            # fresh loop rather than silently dropping the delivery.
            asyncio.run(self._deliver_all(webhooks, record))
            return
        for webhook in webhooks:
            task = loop.create_task(self._deliver_one(webhook, record))
            self._pending_tasks.add(task)
            task.add_done_callback(self._pending_tasks.discard)

    async def _deliver_all(self, webhooks: list[Any], record: Any) -> None:
        for webhook in webhooks:
            await self._deliver_one(webhook, record)

    async def _deliver_one(self, webhook: Webhook, record: Any) -> None:
        from jarvis.mcp.gateway.gateway import ToolCallRecord

        body = json.dumps(
            {
                "event": "mcp_call",
                "domain": record.domain,
                "action": record.action,
                "resource": record.resource,
                "agent_id": record.agent_id,
                "timestamp": record.timestamp,
            }
        ).encode("utf-8")
        signature = sign_payload(webhook.secret, body)
        headers = {"Content-Type": "application/json", "X-Jarvis-Signature": f"sha256={signature}"}

        try:
            await self._transport.post(webhook.url, headers=headers, content=body)
            delivery_record = ToolCallRecord(
                timestamp=time.time(), agent_id="system.webhooks", domain="webhooks",
                action="deliver", resource=webhook.url, allowed=True,
            )
        except Exception as exc:
            # One webhook's failure never blocks another's, and is never
            # swallowed silently (§0.2) — logged loudly and recorded as a
            # typed failure in the shared audit trail.
            logger.warning("webhook delivery failed webhook_id=%s error=%s", webhook.webhook_id, exc)
            delivery_record = ToolCallRecord(
                timestamp=time.time(), agent_id="system.webhooks", domain="webhooks",
                action="deliver", resource=webhook.url, allowed=True, error=str(exc),
            )
        self._gateway.record_external_call(delivery_record)
