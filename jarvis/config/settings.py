"""
Config loading for JARVIS-AI-OS.

One source of truth for non-secret config (Phase 0 / Master Prompt §12.3).
Secrets never live here — they come from the environment / a vault, never
from a committed YAML file.

Precedence (lowest to highest):
    1. DEFAULTS below
    2. config/system.yaml (if present)
    3. environment variables prefixed JARVIS_ (dot path -> JARVIS_A_B_C)
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

DEFAULTS: dict[str, Any] = {
    "app": {
        "name": "jarvis-ai-os",
        "env": "development",
    },
    "logging": {
        "level": "INFO",
        "json": False,
    },
    "eventbus": {
        "queue_max_size": 10_000,
    },
    "mcp": {
        "gateway_host": "127.0.0.1",
        "gateway_port": 8765,
    },
    "search": {
        # Phase 21 (§25): self-hosted SearXNG instance used as the
        # no-API-key search fallback tier. Override with
        # JARVIS_SEARCH_LOCAL_URL if it runs somewhere other than
        # localhost (e.g. the docker-compose service name/port).
        "local_url": "http://localhost:8888",
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _apply_env_overrides(config: dict[str, Any], prefix: str = "JARVIS") -> dict[str, Any]:
    """JARVIS_APP_ENV=production overrides config['app']['env']."""
    result = dict(config)
    for env_key, env_val in os.environ.items():
        if not env_key.startswith(f"{prefix}_"):
            continue
        path = env_key[len(prefix) + 1 :].lower().split("_")
        node = result
        for part in path[:-1]:
            if not isinstance(node.get(part), dict):
                node[part] = {}
            node = node[part]
        node[path[-1]] = env_val
    return result


class Config:
    """Immutable-ish config wrapper with dot-path access."""

    def __init__(self, data: dict[str, Any]):
        self._data = data

    @classmethod
    def load(cls, config_path: Path | None = None) -> "Config":
        merged = dict(DEFAULTS)
        if config_path is None:
            config_path = Path(__file__).parent / "system.yaml"
        if config_path.exists():
            with open(config_path, "r", encoding="utf-8") as fh:
                file_config = yaml.safe_load(fh) or {}
            merged = _deep_merge(merged, file_config)
        merged = _apply_env_overrides(merged)
        return cls(merged)

    def get(self, dotted_key: str, default: Any = None) -> Any:
        node: Any = self._data
        for part in dotted_key.split("."):
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                return default
        return node

    def as_dict(self) -> dict[str, Any]:
        return dict(self._data)
