"""
Cloud MLM provider (Master Prompt §4.1) - real HTTP-backed embedding and
classification API calls, same shape as every other cloud provider in
this codebase: a real endpoint + key, an injectable transport so tests
can force specific failures without hitting the network, and no code
path that returns a placeholder/empty result on failure - callers must
see the real error (§0.2, §0.3).

`api_url` is the provider's base URL; `embed()` calls `{api_url}/embed`
and `classify()` calls `{api_url}/classify` - two related operations on
one deployed model, same convention a real hosted embeddings+classification
API would use.
"""
from __future__ import annotations

import os
from typing import Any, Protocol

import httpx

from jarvis.rag.mlm.base import ClassificationResult, EmbeddingResult


class MLMProviderError(Exception):
    """Base for all MLM-provider failures. Always carries a real cause."""


class MLMAuthError(MLMProviderError):
    """API key missing or rejected (401/403)."""


class MLMUnavailableError(MLMProviderError):
    """Network failure, timeout, non-2xx, or malformed/empty response."""


class MLMHttpTransport(Protocol):
    async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response: ...


class HttpxMLMTransport:
    def __init__(self, timeout_s: float = 30.0):
        self._timeout_s = timeout_s

    async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.post(url, headers=headers, json=json)


class CloudMLMProvider:
    tier = "cloud"

    def __init__(
        self,
        name: str,
        api_url: str,
        api_key: str | None = None,
        api_key_env: str = "JARVIS_MLM_API_KEY",
        transport: MLMHttpTransport | None = None,
    ):
        self.name = name
        self._api_url = api_url.rstrip("/")
        self._api_key = api_key if api_key is not None else os.environ.get(api_key_env)
        self._transport = transport or HttpxMLMTransport()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}

    async def embed(self, text: str, **kwargs: Any) -> EmbeddingResult:
        if not self._api_key:
            raise MLMAuthError(f"no API key configured for cloud MLM '{self.name}'")

        try:
            response = await self._transport.post(
                f"{self._api_url}/embed",
                headers=self._headers(),
                json={"model": self.name, "text": text, **kwargs},
            )
        except httpx.HTTPError as exc:
            raise MLMUnavailableError(f"network error calling '{self.name}' embed: {exc}") from exc

        if response.status_code in (401, 403):
            raise MLMAuthError(f"'{self.name}' rejected credentials: HTTP {response.status_code}")
        if response.status_code != 200:
            raise MLMUnavailableError(
                f"'{self.name}' embed returned HTTP {response.status_code}: {response.text[:200]}"
            )

        try:
            payload = response.json()
            vector = [float(v) for v in payload["embedding"]]
        except (ValueError, KeyError, TypeError) as exc:
            raise MLMUnavailableError(f"unexpected embed response shape from '{self.name}': {exc}") from exc

        if not vector:
            # A 200 with an empty vector is indistinguishable from success
            # unless we treat it as one (§0.2) - a real embedding call
            # never legitimately produces a zero-length vector.
            raise MLMUnavailableError(f"'{self.name}' returned HTTP 200 with an empty embedding")

        return EmbeddingResult(vector=vector, dim=len(vector), provider_name=self.name, tier="cloud")

    async def classify(self, text: str, labels: list[str], **kwargs: Any) -> ClassificationResult:
        if not self._api_key:
            raise MLMAuthError(f"no API key configured for cloud MLM '{self.name}'")
        if not labels:
            raise ValueError("classify() requires at least one candidate label")

        try:
            response = await self._transport.post(
                f"{self._api_url}/classify",
                headers=self._headers(),
                json={"model": self.name, "text": text, "labels": labels, **kwargs},
            )
        except httpx.HTTPError as exc:
            raise MLMUnavailableError(f"network error calling '{self.name}' classify: {exc}") from exc

        if response.status_code in (401, 403):
            raise MLMAuthError(f"'{self.name}' rejected credentials: HTTP {response.status_code}")
        if response.status_code != 200:
            raise MLMUnavailableError(
                f"'{self.name}' classify returned HTTP {response.status_code}: {response.text[:200]}"
            )

        try:
            payload = response.json()
            label = payload["label"]
            score = float(payload["score"])
        except (ValueError, KeyError, TypeError) as exc:
            raise MLMUnavailableError(f"unexpected classify response shape from '{self.name}': {exc}") from exc

        if not label or label not in labels:
            raise MLMUnavailableError(
                f"'{self.name}' classify returned label {label!r} not among requested labels {labels}"
            )

        return ClassificationResult(label=label, score=score, provider_name=self.name, tier="cloud")
