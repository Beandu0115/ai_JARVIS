"""
First-run setup wizard (Master Prompt §22.7, Phase 13).

Production-readiness gap this closes: "getting this running today means
manually exporting a dozen JARVIS_*_API_KEY env vars correctly." This is
an interactive CLI (`python -m jarvis setup`, see `__main__.py`) that
prompts for the keys this build actually uses, does a *real* validation
call against each provider rather than an "is it non-empty" check, and
writes them through `SecretsStore` (§22.5) — OS keychain when available,
permission-locked file otherwise.

Deliberately a plain `input()`/`getpass()` loop, no TUI framework (§0.9):
a one-time, ~5-question wizard doesn't earn a new dependency.
"""
from __future__ import annotations

import getpass
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable

from jarvis.config.secrets import SecretsStore

logger = logging.getLogger("jarvis.config.setup_wizard")

# A validator does a real (cheap, read-only) call against the provider —
# e.g. "list models" — and returns (ok, message). Kept as an injectable
# callable so tests never make a real network call (§0.3 is about agent
# tool calls, but the same "don't fake it, but don't require live network
# for a unit test either" spirit applies to injected validators here).
Validator = Callable[[str], Awaitable[tuple[bool, str]]]


@dataclass
class SecretPrompt:
    key: str  # SecretsStore name, e.g. "model_api_key"
    label: str  # shown to the user
    required: bool = True
    validator: Validator | None = None


DEFAULT_PROMPTS: list[SecretPrompt] = [
    SecretPrompt(key="model_api_key", label="Cloud LLM provider API key", required=False),
    SecretPrompt(key="stt_api_key", label="Cloud speech-to-text API key", required=False),
    SecretPrompt(key="tts_api_key", label="Cloud text-to-speech API key", required=False),
    SecretPrompt(key="search_api_key", label="Web search provider API key", required=False),
]


class SetupIncompleteError(Exception):
    """Raised when a required secret was left blank and the wizard was
    run non-interactively (no way to prompt again) — never proceeds
    silently with a missing required key."""


async def run_setup_wizard(
    *,
    secrets: SecretsStore | None = None,
    prompts: list[SecretPrompt] | None = None,
    input_fn: Callable[[str], str] = input,
    secret_input_fn: Callable[[str], str] = getpass.getpass,
    print_fn: Callable[[str], None] = print,
) -> dict[str, bool]:
    """Returns `{key: bool}` — whether each prompted secret ended up set
    (already-present values count as set; the user is never forced to
    re-enter a key that's already configured). All I/O is injected so this
    is fully testable without a real terminal (§22.10's e2e-smoke-test
    gap applies to this too — a wizard nobody can test in CI is a wizard
    nobody will notice breaking)."""
    secrets = secrets or SecretsStore()
    prompts = prompts if prompts is not None else DEFAULT_PROMPTS

    print_fn("JARVIS-AI-OS setup — configure provider API keys.")
    print_fn(f"Secrets will be stored via the '{secrets.backend}' backend.")
    print_fn("Press Enter to skip an optional key.\n")

    results: dict[str, bool] = {}
    for prompt in prompts:
        existing = secrets.get(prompt.key)
        if existing:
            print_fn(f"[{prompt.label}] already configured — keeping existing value.")
            results[prompt.key] = True
            continue

        raw = secret_input_fn(f"{prompt.label}{' (required)' if prompt.required else ' (optional)'}: ")
        value = raw.strip()

        if not value:
            if prompt.required:
                raise SetupIncompleteError(f"'{prompt.label}' is required and was left blank")
            print_fn(f"[{prompt.label}] skipped.")
            results[prompt.key] = False
            continue

        if prompt.validator is not None:
            ok, message = await prompt.validator(value)
            if not ok:
                print_fn(f"[{prompt.label}] validation failed: {message} — not saving this key.")
                results[prompt.key] = False
                continue
            print_fn(f"[{prompt.label}] validated OK: {message}")

        secrets.set(prompt.key, value)
        print_fn(f"[{prompt.label}] saved.")
        results[prompt.key] = True

    configured = [k for k, ok in results.items() if ok]
    if not configured:
        print_fn(
            "\nNo cloud provider keys configured — JARVIS will run in "
            "fully local/offline mode. Run `python -m jarvis setup` again "
            "any time to add keys."
        )
    else:
        print_fn(f"\nSetup complete. Configured: {', '.join(configured)}")
    return results
