"""
Cloud VLM provider (Master Prompt §4.1) - a real HTTP-backed vision API
call, same shape as `GroqWhisperProvider` (Phase 4) and `CloudModelProvider`
(Phase 3): a real endpoint + key, an injectable transport so tests can
force specific failures without hitting the network, and no code path that
returns a placeholder description on failure - callers must see the real
error (§0.2, §0.3).
"""
from __future__ import annotations

import os
from typing import Any, Protocol

import httpx

from jarvis.vision.vlm.base import VisionResult


class VLMProviderError(Exception):
    """Base for all VLM-provider failures. Always carries a real cause."""


class VLMAuthError(VLMProviderError):
    """API key missing or rejected (401/403)."""


class VLMUnavailableError(VLMProviderError):
    """Network failure, timeout, non-2xx, or malformed response."""


class VLMHttpTransport(Protocol):
    async def post(
        self, url: str, *, headers: dict[str, str], files: dict[str, Any], data: dict[str, Any]
    ) -> httpx.Response: ...


class HttpxVLMTransport:
    """Real transport used in production."""

    def __init__(self, timeout_s: float = 30.0):
        self._timeout_s = timeout_s

    async def post(
        self, url: str, *, headers: dict[str, str], files: dict[str, Any], data: dict[str, Any]
    ) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.post(url, headers=headers, files=files, data=data)


class CloudVLMProvider:
    """
    Generic cloud VLM provider. `name` identifies which configured vision
    model this is (e.g. "claude-vision", "gpt-4o-vision") for the
    router/model-switcher to select by name; `api_url` is that model's real
    vision-completion endpoint. Requires an API key - raises rather than
    silently degrading on a missing one, same rule as every other cloud
    provider in this codebase.
    """

    tier = "cloud"

    def __init__(
        self,
        name: str,
        api_url: str,
        api_key: str | None = None,
        api_key_env: str = "JARVIS_VLM_API_KEY",
        transport: VLMHttpTransport | None = None,
    ):
        self.name = name
        self._api_url = api_url
        self._api_key = api_key if api_key is not None else os.environ.get(api_key_env)
        self._transport = transport or HttpxVLMTransport()

    async def analyze(
        self, image: bytes, prompt: str = "Describe this screen.", filename: str = "screen.png", **kwargs: Any
    ) -> VisionResult:
        if not self._api_key:
            raise VLMAuthError(f"no API key configured for cloud VLM '{self.name}'")

        try:
            response = await self._transport.post(
                self._api_url,
                headers={"Authorization": f"Bearer {self._api_key}"},
                files={"image": (filename, image)},
                data={"model": self.name, "prompt": prompt, **kwargs},
            )
        except httpx.HTTPError as exc:
            raise VLMUnavailableError(f"network error calling '{self.name}': {exc}") from exc

        if response.status_code in (401, 403):
            raise VLMAuthError(f"'{self.name}' rejected credentials: HTTP {response.status_code}")
        if response.status_code != 200:
            raise VLMUnavailableError(
                f"'{self.name}' returned HTTP {response.status_code}: {response.text[:200]}"
            )

        try:
            payload = response.json()
            text = payload["text"]
        except (ValueError, KeyError, TypeError) as exc:
            raise VLMUnavailableError(f"unexpected response shape from '{self.name}': {exc}") from exc

        if not text:
            # A 200 with an empty description is indistinguishable from success
            # unless we treat it as one (§0.2) - real APIs don't return empty
            # strings for a real image, so this means something went wrong upstream.
            raise VLMUnavailableError(f"'{self.name}' returned HTTP 200 with an empty description")

        return VisionResult(text=text, provider_name=self.name, tier="cloud")
