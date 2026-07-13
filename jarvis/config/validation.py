"""
Startup config validation (Master Prompt §22.6, Phase 13).

Production-readiness gap this closes: today a bad or missing setting
(no LLM provider key at all, an out-of-range port, a malformed log level)
surfaces as an arbitrary exception three tool-calls deep into a task, not
at boot. §0.2's "never fail silently" rule applies just as much to *config
shape* as to a tool call's return value — a `ConfigValidationError` raised
at the top of `boot/app.py`, before any service starts, with the *full*
list of problems in one message, is what makes that failure fast and
legible instead of a scavenger hunt through a stack trace.

Deliberately schema-light rather than pulling in a config-schema
dependency (§0.9): this is a flat list of small, named check functions —
easy to read top to bottom, easy to add one more line to when the next
setting needs a rule.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from jarvis.config.secrets import SecretsStore

_VALID_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


class ConfigValidationError(Exception):
    """Raised with every problem found, not just the first one — a person
    fixing config should not have to re-run the app once per typo."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        joined = "\n".join(f"  - {p}" for p in problems)
        super().__init__(f"{len(problems)} configuration problem(s) found:\n{joined}")


@dataclass
class ConfigCheck:
    name: str
    fn: Callable[[Any, SecretsStore], str | None]  # returns a problem string, or None if OK


def _check_log_level(config: Any, _secrets: SecretsStore) -> str | None:
    level = str(config.get("logging.level", "INFO")).upper()
    if level not in _VALID_LOG_LEVELS:
        return f"logging.level={level!r} is not one of {sorted(_VALID_LOG_LEVELS)}"
    return None


def _check_mcp_port(config: Any, _secrets: SecretsStore) -> str | None:
    port = config.get("mcp.gateway_port")
    if port is None:
        return None
    try:
        port_int = int(port)
    except (TypeError, ValueError):
        return f"mcp.gateway_port={port!r} is not an integer"
    if not (0 < port_int < 65536):
        return f"mcp.gateway_port={port_int} is outside the valid 1-65535 range"
    return None


def _check_at_least_one_model_provider(config: Any, secrets: SecretsStore) -> str | None:
    """The conversation loop (§22.7) has nothing to talk to at all without
    this — this is the single most common "why doesn't it respond" support
    question, so it fails at boot with a clear message instead of at the
    first user turn. `models.local.enabled` defaults to `True` because
    `boot/app.py` always registers the always-available `LocalModelProvider`
    fallback unconditionally (§4.2's "local is never a hard dependency"
    promise cuts both ways: it's also never *unavailable* by default) —
    this check only ever fires if a config explicitly turns local off
    AND no cloud key is configured, which would otherwise leave the
    router with zero providers at all."""
    cloud_key = secrets.get("model_api_key") or secrets.get("anthropic_api_key")
    local_configured = bool(config.get("models.local.enabled", True))
    if not cloud_key and not local_configured:
        return (
            "no model provider configured: set a cloud API key "
            "(JARVIS_MODEL_API_KEY) or enable a local provider "
            "(models.local.enabled: true) in config"
        )
    return None


def _check_ui_host(config: Any, _secrets: SecretsStore) -> str | None:
    host = config.get("ui.host", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost", "::1") and not config.get(
        "ui.auth_token_set", False
    ):
        return (
            f"ui.host={host!r} is not localhost and ui.auth_token_set is not true — "
            "the dashboard can trip the kill switch and approve pending actions "
            "with zero authentication; either bind to localhost or set an auth token"
        )
    return None


DEFAULT_CHECKS: list[ConfigCheck] = [
    ConfigCheck("logging.level", _check_log_level),
    ConfigCheck("mcp.gateway_port", _check_mcp_port),
    ConfigCheck("model provider present", _check_at_least_one_model_provider),
    ConfigCheck("ui.host / auth", _check_ui_host),
]


def validate_config(
    config: Any,
    secrets: SecretsStore | None = None,
    *,
    checks: list[ConfigCheck] | None = None,
) -> None:
    """Raises `ConfigValidationError` listing every problem found. Returns
    `None` (not `True`) on success — success has nothing to report, per
    §0.2's "an empty result and a failure must never look the same"
    applied here as "silence on success, an exception with the full list
    on failure," never a partial/ambiguous return value."""
    secrets = secrets or SecretsStore()
    checks = checks if checks is not None else DEFAULT_CHECKS

    problems: list[str] = []
    for check in checks:
        problem = check.fn(config, secrets)
        if problem:
            problems.append(f"[{check.name}] {problem}")

    if problems:
        raise ConfigValidationError(problems)
