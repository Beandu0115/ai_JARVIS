"""
Cloud LCM provider (Master Prompt §4.1) - a real HTTP-backed image
generation API call, same shape as every other cloud provider in this
codebase: a real endpoint + key, an injectable transport so tests can
force specific failures without hitting the network, and no code path
that returns a placeholder image on failure - callers must see the real
error (§0.2, §0.3).

The response is expected as JSON with a base64-encoded image body
(`{"image_b64": "..."}`) rather than multipart/binary, matching typical
hosted image-generation APIs (prompt in, JSON-with-base64-payload out).
"""
from __future__ import annotations

import base64
import binascii
import os
from typing import Any, Protocol

import httpx

from jarvis.vision.lcm.base import GeneratedImage


class LCMProviderError(Exception):
    """Base for all LCM-provider failures. Always carries a real cause."""


class LCMAuthError(LCMProviderError):
    """API key missing or rejected (401/403)."""


class LCMUnavailableError(LCMProviderError):
    """Network failure, timeout, non-2xx, or malformed/empty response."""


class LCMHttpTransport(Protocol):
    async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response: ...


class HttpxLCMTransport:
    def __init__(self, timeout_s: float = 60.0):
        self._timeout_s = timeout_s

    async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.post(url, headers=headers, json=json)


class CloudLCMProvider:
    """
    Generic cloud image-generation provider. `name` identifies which
    configured LCM deployment this is; `api_url` is its real
    text-to-image endpoint. Requires an API key - raises rather than
    silently degrading on a missing one, same rule as every other cloud
    provider in this codebase.
    """

    tier = "cloud"

    def __init__(
        self,
        name: str,
        api_url: str,
        api_key: str | None = None,
        api_key_env: str = "JARVIS_LCM_API_KEY",
        transport: LCMHttpTransport | None = None,
    ):
        self.name = name
        self._api_url = api_url
        self._api_key = api_key if api_key is not None else os.environ.get(api_key_env)
        self._transport = transport or HttpxLCMTransport()

    async def generate(self, prompt: str, **kwargs: Any) -> GeneratedImage:
        if not self._api_key:
            raise LCMAuthError(f"no API key configured for cloud LCM '{self.name}'")

        try:
            response = await self._transport.post(
                self._api_url,
                headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
                json={"model": self.name, "prompt": prompt, **kwargs},
            )
        except httpx.HTTPError as exc:
            raise LCMUnavailableError(f"network error calling '{self.name}': {exc}") from exc

        if response.status_code in (401, 403):
            raise LCMAuthError(f"'{self.name}' rejected credentials: HTTP {response.status_code}")
        if response.status_code != 200:
            raise LCMUnavailableError(
                f"'{self.name}' returned HTTP {response.status_code}: {response.text[:200]}"
            )

        try:
            payload = response.json()
            image_b64 = payload["image_b64"]
            mime_type = payload.get("mime_type", "image/png")
        except (ValueError, KeyError, TypeError) as exc:
            raise LCMUnavailableError(f"unexpected response shape from '{self.name}': {exc}") from exc

        try:
            image_bytes = base64.b64decode(image_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise LCMUnavailableError(f"'{self.name}' returned undecodable base64 image data: {exc}") from exc

        if not image_bytes:
            # A 200 with an empty image is indistinguishable from success
            # unless we treat it as one (§0.2) - a real generation call
            # never legitimately produces zero image bytes.
            raise LCMUnavailableError(f"'{self.name}' returned HTTP 200 with an empty image")

        return GeneratedImage(image_bytes=image_bytes, provider_name=self.name, tier="cloud", mime_type=mime_type)
