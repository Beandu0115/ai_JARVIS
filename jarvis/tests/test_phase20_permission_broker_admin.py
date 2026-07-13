"""
Phase 20 (Master Prompt §25): admin-only domain gating on
`PermissionBroker.enforce_for_user`.

This is the Definition of Done's explicit bar: a non-admin user's
shell-MCP and MCP-management calls are denied by `PermissionBroker` with
a typed error, proven by a forced-denial test — not just documented as a
rule (§0.1).
"""
from __future__ import annotations

from dataclasses import dataclass

import pytest

from jarvis.security.permission_broker import (
    ADMIN_ONLY_DOMAINS,
    AdminPrivilegeRequiredError,
    PermissionBroker,
    PermissionDenied,
    Scope,
)


@dataclass
class _FakeUser:
    """Minimal stand-in for `jarvis.security.users.User` — only needs
    `user_id`/`is_admin`, proving `enforce_for_user` is duck-typed and has
    no real import dependency on the users module."""

    user_id: str
    is_admin: bool


def test_admin_only_domains_includes_shell_and_mcp_management():
    assert "shell" in ADMIN_ONLY_DOMAINS
    assert "mcp_management" in ADMIN_ONLY_DOMAINS


def test_non_admin_shell_call_is_denied_with_typed_error():
    broker = PermissionBroker()
    broker.grant("agent.coding", Scope("shell", "run", "/proj"))
    user = _FakeUser(user_id="u-1", is_admin=False)

    with pytest.raises(AdminPrivilegeRequiredError):
        broker.enforce_for_user(
            user=user, agent_id="agent.coding", requested=Scope("shell", "run", "/proj")
        )


def test_non_admin_mcp_management_call_is_denied():
    broker = PermissionBroker()
    broker.grant("agent.system", Scope("mcp_management", "register", "*"))
    user = _FakeUser(user_id="u-1", is_admin=False)

    with pytest.raises(AdminPrivilegeRequiredError):
        broker.enforce_for_user(
            user=user,
            agent_id="agent.system",
            requested=Scope("mcp_management", "register", "*"),
        )


def test_admin_user_shell_call_still_requires_the_underlying_scope_grant():
    """Being an admin bypasses the *privilege* gate, not the existing
    per-agent scope check — an admin whose agent was never granted the
    scope still gets `PermissionDenied`, not a silent bypass."""
    broker = PermissionBroker()
    admin = _FakeUser(user_id="admin-1", is_admin=True)

    with pytest.raises(PermissionDenied):
        broker.enforce_for_user(
            user=admin, agent_id="agent.coding", requested=Scope("shell", "run", "/proj")
        )


def test_admin_user_with_granted_scope_succeeds():
    broker = PermissionBroker()
    broker.grant("agent.coding", Scope("shell", "run", "/proj"))
    admin = _FakeUser(user_id="admin-1", is_admin=True)

    broker.enforce_for_user(
        user=admin, agent_id="agent.coding", requested=Scope("shell", "run", "/proj")
    )  # must not raise


def test_non_admin_call_to_a_non_admin_domain_is_unaffected():
    """A domain outside ADMIN_ONLY_DOMAINS (e.g. filesystem) is governed
    purely by the existing scope check — the admin gate never applies to
    it, so a non-admin with a real grant still succeeds."""
    broker = PermissionBroker()
    broker.grant("agent.coding", Scope("filesystem", "write", "/proj"))
    user = _FakeUser(user_id="u-1", is_admin=False)

    broker.enforce_for_user(
        user=user, agent_id="agent.coding", requested=Scope("filesystem", "write", "/proj")
    )  # must not raise


def test_denied_admin_gate_is_logged_to_the_same_audit_trail():
    broker = PermissionBroker()
    user = _FakeUser(user_id="u-1", is_admin=False)
    with pytest.raises(AdminPrivilegeRequiredError):
        broker.enforce_for_user(
            user=user, agent_id="agent.coding", requested=Scope("shell", "run", "/proj")
        )
    records = broker.audit_log()
    assert any(r.agent_id == "agent.coding" and not r.allowed for r in records)
