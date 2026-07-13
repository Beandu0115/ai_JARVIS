"""
Cloud STT provider (Master Prompt §7) - Groq-Whisper, a real HTTP-backed
API call, same shape as `CloudModelProvider` (Phase 3) and
`BraveSearchProvider` (Phase 2): a real endpoint + key, an injectable
transport so tests can force specific failures without hitting the
network, and no code path that returns placeholder/empty text on failure
- callers must see the real error (§0.2, §0.3 - no scraping, no fake data).
"""
from __future__ import annotations

import os
from typing import Any, Protocol

import httpx

from jarvis.speech.stt.base import TranscriptionResult


class STTProviderError(Exception):
    """Base for all STT-provider failures. Always carries a real cause."""


class STTAuthError(STTProviderError):
    """API key missing or rejected (401/403)."""


class STTUnavailableError(STTProviderError):
    """Network failure, timeout, non-2xx, or malformed response."""


class STTHttpTransport(Protocol):
    async def post(
        self, url: str, *, headers: dict[str, str], files: dict[str, Any], data: dict[str, Any]
    ) -> httpx.Response: ...


class HttpxSTTTransport:
    """Real transport used in production."""

    def __init__(self, timeout_s: float = 30.0):
        self._timeout_s = timeout_s

    async def post(
        self, url: str, *, headers: dict[str, str], files: dict[str, Any], data: dict[str, Any]
    ) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.post(url, headers=headers, files=files, data=data)


class GroqWhisperProvider:
    """
    Real STT API client (api.groq.com/openai/v1/audio/transcriptions).

    Requires `JARVIS_STT_API_KEY` in the environment. Raises on a missing
    key rather than silently degrading - same rule as the search/LLM
    providers: a missing key is a configuration error, not a "try anyway"
    situation.
    """

    API_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
    tier = "cloud"

    def __init__(
        self,
        name: str = "groq-whisper-large-v3",
        model: str = "whisper-large-v3",
        api_key: str | None = None,
        api_key_env: str = "JARVIS_STT_API_KEY",
        transport: STTHttpTransport | None = None,
    ):
        self.name = name
        self._model = model
        self._api_key = api_key if api_key is not None else os.environ.get(api_key_env)
        self._transport = transport or HttpxSTTTransport()

    async def transcribe(
        self, audio: bytes, filename: str = "audio.wav", language: str | None = None, **kwargs: Any
    ) -> TranscriptionResult:
        if not self._api_key:
            raise STTAuthError(f"no API key configured for cloud STT model '{self.name}'")

        data: dict[str, Any] = {"model": self._model}
        if language:
            data["language"] = language

        try:
            response = await self._transport.post(
                self.API_URL,
                headers={"Authorization": f"Bearer {self._api_key}"},
                files={"file": (filename, audio)},
                data=data,
            )
        except httpx.HTTPError as exc:
            raise STTUnavailableError(f"network error calling '{self.name}': {exc}") from exc

        if response.status_code in (401, 403):
            raise STTAuthError(f"'{self.name}' rejected credentials: HTTP {response.status_code}")
        if response.status_code != 200:
            raise STTUnavailableError(
                f"'{self.name}' returned HTTP {response.status_code}: {response.text[:200]}"
            )

        try:
            payload = response.json()
            text = payload["text"]
        except (ValueError, KeyError, TypeError) as exc:
            raise STTUnavailableError(f"unexpected response shape from '{self.name}': {exc}") from exc

        return TranscriptionResult(
            text=text, provider_name=self.name, tier="cloud", language=language
        )
