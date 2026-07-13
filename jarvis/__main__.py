"""
`python -m jarvis` — the CLI entrypoint (Master Prompt §22.1/§22.7, Phase 13).

This is what closes the "there is no `main.py`" gap for a person actually
running the thing, not just importing its pieces. Also registered as a
console script (`jarvis`) in `pyproject.toml`'s `[project.scripts]`, per
§22.12's packaging-distribution gap.

Subcommands, deliberately small (§0.9 — a real argparse-subcommand CLI
framework would be overkill for four verbs):

  jarvis setup        — first-run wizard (§22.7): prompts for and stores
                         provider API keys.
  jarvis run          — starts the assembled app (§22.1) and blocks until
                         Ctrl-C / SIGTERM, dashboard-only.
  jarvis run --cli    — same, but also runs a text conversation loop
                         (§22.2) in this terminal.
  jarvis healthcheck   — builds the app, runs every health check (§22.4),
                         prints the result, and exits with a non-zero
                         status if unhealthy — the thing a systemd
                         `ExecStartPost=` or container `HEALTHCHECK` calls.
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from jarvis.boot.app import JarvisApp
from jarvis.config.setup_wizard import run_setup_wizard
from jarvis.config.validation import ConfigValidationError
from jarvis.models.compare import ModelCompareTool, blind_label


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jarvis", description="JARVIS-AI-OS")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("setup", help="Interactive first-run setup wizard")

    run_parser = sub.add_parser("run", help="Start JARVIS")
    run_parser.add_argument(
        "--cli", action="store_true", help="Also run a text conversation loop in this terminal"
    )
    run_parser.add_argument("--data-dir", default=None, help="Override the data directory")

    healthcheck_parser = sub.add_parser("healthcheck", help="Build the app and report health, then exit")
    healthcheck_parser.add_argument("--data-dir", default=None)

    compare_parser = sub.add_parser(
        "compare", help="Send one prompt to every configured model and show responses blind (Phase 27)"
    )
    compare_parser.add_argument("prompt", help="The prompt to send to every model")
    compare_parser.add_argument(
        "--models", default=None, help="Comma-separated model names (default: every registered model)"
    )
    compare_parser.add_argument(
        "--reveal", action="store_true", help="Show real model names instead of blind labels"
    )
    compare_parser.add_argument("--data-dir", default=None)

    tokens_parser = sub.add_parser("tokens", help="Manage API tokens (Phase 28)")
    tokens_sub = tokens_parser.add_subparsers(dest="tokens_action", required=True)
    tokens_create = tokens_sub.add_parser("create", help="Create a new API token")
    tokens_create.add_argument("name")
    tokens_create.add_argument("--domains", required=True, help="Comma-separated MCP domains")
    tokens_create.add_argument("--data-dir", default=None)
    tokens_list = tokens_sub.add_parser("list", help="List API tokens")
    tokens_list.add_argument("--data-dir", default=None)
    tokens_revoke = tokens_sub.add_parser("revoke", help="Revoke an API token")
    tokens_revoke.add_argument("token_id")
    tokens_revoke.add_argument("--data-dir", default=None)

    webhooks_parser = sub.add_parser("webhooks", help="Manage outbound webhooks (Phase 28)")
    webhooks_sub = webhooks_parser.add_subparsers(dest="webhooks_action", required=True)
    webhooks_create = webhooks_sub.add_parser("create", help="Create a new webhook")
    webhooks_create.add_argument("name")
    webhooks_create.add_argument("url")
    webhooks_create.add_argument("--domains", required=True, help="Comma-separated MCP domains")
    webhooks_create.add_argument("--data-dir", default=None)
    webhooks_list = webhooks_sub.add_parser("list", help="List webhooks")
    webhooks_list.add_argument("--data-dir", default=None)
    webhooks_revoke = webhooks_sub.add_parser("revoke", help="Revoke a webhook")
    webhooks_revoke.add_argument("webhook_id")
    webhooks_revoke.add_argument("--data-dir", default=None)

    return parser


async def _cmd_setup() -> int:
    try:
        await run_setup_wizard()
    except KeyboardInterrupt:
        print("\nSetup cancelled.")
        return 1
    return 0


async def _cmd_run(*, cli: bool, data_dir: str | None) -> int:
    try:
        app = await JarvisApp.build(data_dir=data_dir)
    except ConfigValidationError as exc:
        print(f"JARVIS cannot start — configuration is invalid:\n{exc}", file=sys.stderr)
        print("\nRun `python -m jarvis setup` to configure provider API keys.", file=sys.stderr)
        return 1

    print(f"Starting JARVIS. Dashboard: {app.ui_server.url}?token={app.auth_token}")  # type: ignore[union-attr]
    await app.run_forever(cli=cli)
    return 0


async def _cmd_healthcheck(*, data_dir: str | None) -> int:
    try:
        app = await JarvisApp.build(data_dir=data_dir)
    except ConfigValidationError as exc:
        print(f"unhealthy — configuration invalid:\n{exc}", file=sys.stderr)
        return 1

    report = app.health.run()
    print(f"status: {report.overall.value}")
    for check in report.checks:
        print(f"  - {check.name}: {check.state.value} ({check.detail})")
    return 0 if report.overall.value != "unhealthy" else 1


async def _cmd_compare(*, prompt: str, models: str | None, reveal: bool, data_dir: str | None) -> int:
    try:
        app = await JarvisApp.build(data_dir=data_dir)
    except ConfigValidationError as exc:
        print(f"JARVIS cannot start — configuration is invalid:\n{exc}", file=sys.stderr)
        return 1

    model_names = [m.strip() for m in models.split(",")] if models else None
    tool = ModelCompareTool(app.model_router)
    panes = await tool.compare(prompt, models=model_names)

    if not panes:
        print("No models registered — nothing to compare.")
        return 1

    if reveal:
        for pane in panes:
            print(f"=== {pane.model} ({pane.tier or 'unknown'}{', degraded' if pane.degraded else ''}) ===")
            print(pane.text if pane.ok else f"[error] {pane.error}")
            print()
    else:
        blind_panes, _reveal_map = blind_label(panes)
        for bp in blind_panes:
            print(f"=== {bp['label']} ===")
            print(bp["text"] if bp["ok"] else f"[error] {bp['error']}")
            print()
        print("Run again with --reveal to see which model produced which response.")
        # `_reveal_map` is intentionally unused here - printing it would
        # defeat the entire point of blind comparison.

    return 0


async def _cmd_tokens(*, action: str, data_dir: str | None, name: str | None = None,
                       domains: str | None = None, token_id: str | None = None) -> int:
    try:
        app = await JarvisApp.build(data_dir=data_dir)
    except ConfigValidationError as exc:
        print(f"JARVIS cannot start — configuration is invalid:\n{exc}", file=sys.stderr)
        return 1

    # The CLI operator is the machine owner — same admin-equivalent
    # posture the rest of this CLI already assumes for a single-user
    # install (§0.9). The call still goes through the real gateway/broker
    # (§10.1), it just skips the *human* dashboard-login layer that only
    # exists once multi-user mode is turned on.
    if action == "create":
        assert name is not None and domains is not None
        result = await app.mcp_gateway.call(
            "agent.system", domain="api_tokens", action="create", resource="*",
            name=name, domains=[d.strip() for d in domains.split(",")],
            created_by_user_id="cli",
        )
        print(f"Created token '{result['name']}' (id={result['token_id']})")
        print(f"Raw token (shown once — store it now): {result['raw_token']}")
    elif action == "list":
        tokens = await app.mcp_gateway.call("agent.system", domain="api_tokens", action="list", resource="*")
        if not tokens:
            print("No API tokens.")
        for t in tokens:
            status = "revoked" if t["revoked"] else "active"
            print(f"  {t['token_id']}  {t['name']!r}  domains={t['domains']}  [{status}]")
    elif action == "revoke":
        assert token_id is not None
        await app.mcp_gateway.call("agent.system", domain="api_tokens", action="revoke", resource=token_id)
        print(f"Revoked token {token_id}")
    return 0


async def _cmd_webhooks(*, action: str, data_dir: str | None, name: str | None = None,
                         url: str | None = None, domains: str | None = None,
                         webhook_id: str | None = None) -> int:
    try:
        app = await JarvisApp.build(data_dir=data_dir)
    except ConfigValidationError as exc:
        print(f"JARVIS cannot start — configuration is invalid:\n{exc}", file=sys.stderr)
        return 1

    if action == "create":
        assert name is not None and url is not None and domains is not None
        result = await app.mcp_gateway.call(
            "agent.system", domain="webhooks", action="create", resource=url,
            name=name, url=url, domains=[d.strip() for d in domains.split(",")],
            created_by_user_id="cli",
        )
        print(f"Created webhook '{result['name']}' (id={result['webhook_id']})")
        print(f"Signing secret (shown once — store it now): {result['secret']}")
    elif action == "list":
        webhooks = await app.mcp_gateway.call("agent.system", domain="webhooks", action="list", resource="*")
        if not webhooks:
            print("No webhooks.")
        for w in webhooks:
            status = "revoked" if w["revoked"] else "active"
            print(f"  {w['webhook_id']}  {w['name']!r}  {w['url']}  domains={w['domains']}  [{status}]")
    elif action == "revoke":
        assert webhook_id is not None
        await app.mcp_gateway.call("agent.system", domain="webhooks", action="revoke", resource=webhook_id)
        print(f"Revoked webhook {webhook_id}")
    return 0


def main() -> None:
    parser = _build_parser()
    args = parser.parse_args()

    if args.command == "setup":
        exit_code = asyncio.run(_cmd_setup())
    elif args.command == "run":
        exit_code = asyncio.run(_cmd_run(cli=args.cli, data_dir=args.data_dir))
    elif args.command == "healthcheck":
        exit_code = asyncio.run(_cmd_healthcheck(data_dir=args.data_dir))
    elif args.command == "compare":
        exit_code = asyncio.run(
            _cmd_compare(prompt=args.prompt, models=args.models, reveal=args.reveal, data_dir=args.data_dir)
        )
    elif args.command == "tokens":
        exit_code = asyncio.run(
            _cmd_tokens(
                action=args.tokens_action, data_dir=args.data_dir,
                name=getattr(args, "name", None), domains=getattr(args, "domains", None),
                token_id=getattr(args, "token_id", None),
            )
        )
    elif args.command == "webhooks":
        exit_code = asyncio.run(
            _cmd_webhooks(
                action=args.webhooks_action, data_dir=args.data_dir,
                name=getattr(args, "name", None), url=getattr(args, "url", None),
                domains=getattr(args, "domains", None), webhook_id=getattr(args, "webhook_id", None),
            )
        )
    else:  # pragma: no cover - argparse `required=True` already prevents this
        parser.print_help()
        exit_code = 1

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
