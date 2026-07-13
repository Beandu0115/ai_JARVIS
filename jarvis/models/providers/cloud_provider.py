"""
Cloud model provider (Master Prompt §4.1) - a real HTTP-backed LLM API call.

Same shape as the search provider (Phase 2): a real endpoint + key, an
injectable transport so tests can force specific failures without hitting
the network, and no code path that returns a placeholder response on
failure - callers must see the real error.
"""
from __future__ import annotations

import os
from typing import Any, Protocol

import httpx

from jarvis.models.providers.base import ModelResponse


class CloudModelError(Exception):
    """Base for cloud provider failures."""


class CloudModelAuthError(CloudModelError):
    """API key missing or rejected."""


class CloudModelUnavailableError(CloudModelError):
    """Network failure, timeout, non-2xx, or malformed response."""


class LLMHttpTransport(Protocol):
    async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response: ...


class HttpxLLMTransport:
    def __init__(self, timeout_s: float = 30.0):
        self._timeout_s = timeout_s

    async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.post(url, headers=headers, json=json)


class CloudModelProvider:
    """
    Generic cloud LLM provider. `name` identifies which configured model
    this is (e.g. "claude-sonnet", "gpt-4o") for the router/model-switcher
    to select by name; `api_url` is that model's real completion endpoint.
    """

    tier = "cloud"

    def __init__(
        self,
        name: str,
        api_url: str,
        api_key: str | None = None,
        api_key_env: str = "JARVIS_LLM_API_KEY",
        transport: LLMHttpTransport | None = None,
    ):
        self.name = name
        self._api_url = api_url
        self._api_key = api_key if api_key is not None else os.environ.get(api_key_env)
        self._transport = transport or HttpxLLMTransport()

    async def generate(self, prompt: str, **kwargs: Any) -> ModelResponse:
        if not self._api_key:
            raise CloudModelAuthError(f"no API key configured for cloud model '{self.name}'")

        try:
            response = await self._transport.post(
                self._api_url,
                headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
                json={"model": self.name, "prompt": prompt, **kwargs},
            )
        except httpx.HTTPError as exc:
            raise CloudModelUnavailableError(f"network error calling '{self.name}': {exc}") from exc

        if response.status_code in (401, 403):
            raise CloudModelAuthError(f"'{self.name}' rejected credentials: HTTP {response.status_code}")
        if response.status_code != 200:
            raise CloudModelUnavailableError(
                f"'{self.name}' returned HTTP {response.status_code}: {response.text[:200]}"
            )

        try:
            data = response.json()
            text = data["text"]
        except (ValueError, KeyError, TypeError) as exc:
            raise CloudModelUnavailableError(f"unexpected response shape from '{self.name}': {exc}") from exc

        return ModelResponse(text=text, model_name=self.name, tier="cloud")
