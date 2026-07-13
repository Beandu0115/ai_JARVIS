"""
Cloud SAM provider (Master Prompt §4.1) - a real HTTP-backed segmentation
API call, same shape as every other cloud provider in this codebase: a
real endpoint + key, an injectable transport so tests can force specific
failures without hitting the network, and no code path that returns a
placeholder/empty segmentation on failure - callers must see the real
error (§0.2, §0.3).

Note: an empty `regions` list from a genuine HTTP 200 is a legitimate
result (the image really had nothing segmentable) and is NOT treated as a
failure here - that's different from the VLM cloud provider's empty-text
check, because "no text description" is never a valid answer for a real
image but "no detected regions" can be.
"""
from __future__ import annotations

import os
from typing import Any, Protocol

import httpx

from jarvis.vision.sam.base import Region, SegmentationResult


class SAMProviderError(Exception):
    """Base for all SAM-provider failures. Always carries a real cause."""


class SAMAuthError(SAMProviderError):
    """API key missing or rejected (401/403)."""


class SAMUnavailableError(SAMProviderError):
    """Network failure, timeout, non-2xx, or malformed response."""


class SAMHttpTransport(Protocol):
    async def post(
        self, url: str, *, headers: dict[str, str], files: dict[str, Any], data: dict[str, Any]
    ) -> httpx.Response: ...


class HttpxSAMTransport:
    """Real transport used in production."""

    def __init__(self, timeout_s: float = 30.0):
        self._timeout_s = timeout_s

    async def post(
        self, url: str, *, headers: dict[str, str], files: dict[str, Any], data: dict[str, Any]
    ) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.post(url, headers=headers, files=files, data=data)


class CloudSAMProvider:
    """
    Generic cloud segmentation provider. `name` identifies which configured
    SAM deployment this is; `api_url` is its real segmentation endpoint.
    Requires an API key - raises rather than silently degrading on a
    missing one, same rule as every other cloud provider in this codebase.
    """

    tier = "cloud"

    def __init__(
        self,
        name: str,
        api_url: str,
        api_key: str | None = None,
        api_key_env: str = "JARVIS_SAM_API_KEY",
        transport: SAMHttpTransport | None = None,
    ):
        self.name = name
        self._api_url = api_url
        self._api_key = api_key if api_key is not None else os.environ.get(api_key_env)
        self._transport = transport or HttpxSAMTransport()

    async def segment(self, image: bytes, filename: str = "screen.png", **kwargs: Any) -> SegmentationResult:
        if not self._api_key:
            raise SAMAuthError(f"no API key configured for cloud SAM '{self.name}'")

        try:
            response = await self._transport.post(
                self._api_url,
                headers={"Authorization": f"Bearer {self._api_key}"},
                files={"image": (filename, image)},
                data={"model": self.name, **kwargs},
            )
        except httpx.HTTPError as exc:
            raise SAMUnavailableError(f"network error calling '{self.name}': {exc}") from exc

        if response.status_code in (401, 403):
            raise SAMAuthError(f"'{self.name}' rejected credentials: HTTP {response.status_code}")
        if response.status_code != 200:
            raise SAMUnavailableError(
                f"'{self.name}' returned HTTP {response.status_code}: {response.text[:200]}"
            )

        try:
            payload = response.json()
            regions = [
                Region(bbox=tuple(r["bbox"]), score=r["score"], label=r.get("label"))
                for r in payload["regions"]
            ]
        except (ValueError, KeyError, TypeError) as exc:
            raise SAMUnavailableError(f"unexpected response shape from '{self.name}': {exc}") from exc

        return SegmentationResult(regions=regions, provider_name=self.name, tier="cloud")
