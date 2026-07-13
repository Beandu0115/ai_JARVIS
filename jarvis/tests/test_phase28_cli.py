"""
Phase 28 (§25) - `jarvis tokens` / `jarvis webhooks` CLI subcommands.
"""
from __future__ import annotations

import pytest

from jarvis.__main__ import _build_parser, _cmd_tokens, _cmd_webhooks


def test_parser_accepts_tokens_create_list_revoke():
    parser = _build_parser()

    args = parser.parse_args(["tokens", "create", "ci-bot", "--domains", "filesystem,shell"])
    assert args.command == "tokens"
    assert args.tokens_action == "create"
    assert args.name == "ci-bot"
    assert args.domains == "filesystem,shell"

    args = parser.parse_args(["tokens", "list"])
    assert args.tokens_action == "list"

    args = parser.parse_args(["tokens", "revoke", "abc123"])
    assert args.tokens_action == "revoke"
    assert args.token_id == "abc123"


def test_parser_accepts_webhooks_create_list_revoke():
    parser = _build_parser()

    args = parser.parse_args(
        ["webhooks", "create", "fs-hook", "https://example.com/hook", "--domains", "filesystem"]
    )
    assert args.command == "webhooks"
    assert args.webhooks_action == "create"
    assert args.name == "fs-hook"
    assert args.url == "https://example.com/hook"

    args = parser.parse_args(["webhooks", "list"])
    assert args.webhooks_action == "list"

    args = parser.parse_args(["webhooks", "revoke", "wh123"])
    assert args.webhooks_action == "revoke"
    assert args.webhook_id == "wh123"


@pytest.mark.asyncio
async def test_cmd_tokens_create_list_revoke_round_trips(tmp_path, capsys):
    exit_code = await _cmd_tokens(
        action="create", data_dir=str(tmp_path), name="ci-bot", domains="filesystem"
    )
    assert exit_code == 0
    out = capsys.readouterr().out
    assert "Created token 'ci-bot'" in out
    assert "Raw token" in out

    exit_code = await _cmd_tokens(action="list", data_dir=str(tmp_path))
    assert exit_code == 0
    out = capsys.readouterr().out
    assert "ci-bot" in out
    assert "[active]" in out

    # Pull the token_id back out of the store directly to exercise revoke.
    from jarvis.security.api_tokens import APITokenStore

    store = APITokenStore(path=tmp_path / "api_tokens.json")
    token_id = store.list_tokens()[0].token_id

    exit_code = await _cmd_tokens(action="revoke", data_dir=str(tmp_path), token_id=token_id)
    assert exit_code == 0
    assert f"Revoked token {token_id}" in capsys.readouterr().out

    exit_code = await _cmd_tokens(action="list", data_dir=str(tmp_path))
    out = capsys.readouterr().out
    assert "[revoked]" in out


@pytest.mark.asyncio
async def test_cmd_webhooks_create_list_revoke_round_trips(tmp_path, capsys):
    exit_code = await _cmd_webhooks(
        action="create", data_dir=str(tmp_path), name="fs-hook",
        url="https://example.com/hook", domains="filesystem",
    )
    assert exit_code == 0
    out = capsys.readouterr().out
    assert "Created webhook 'fs-hook'" in out
    assert "Signing secret" in out

    exit_code = await _cmd_webhooks(action="list", data_dir=str(tmp_path))
    out = capsys.readouterr().out
    assert "fs-hook" in out
    assert "[active]" in out

    from jarvis.notifications.webhooks import WebhookRegistry

    registry = WebhookRegistry(path=tmp_path / "webhooks.json")
    webhook_id = registry.list_webhooks()[0].webhook_id

    exit_code = await _cmd_webhooks(action="revoke", data_dir=str(tmp_path), webhook_id=webhook_id)
    assert exit_code == 0
    assert f"Revoked webhook {webhook_id}" in capsys.readouterr().out

    exit_code = await _cmd_webhooks(action="list", data_dir=str(tmp_path))
    out = capsys.readouterr().out
    assert "[revoked]" in out
