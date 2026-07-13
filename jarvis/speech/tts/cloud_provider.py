"""
Cloud TTS provider (Master Prompt §7) - "Edge-TTS" primary tier.

Per §0.3 ("if an official API with a key exists, use it from day one -
never scrape"), this talks to the officially-documented Azure Cognitive
Services Speech REST endpoint (the keyed, supported service behind the
neural "Edge" voices named in §7), not the unofficial reverse-engineered
edge-tts websocket trick some community libraries use. Same shape as
every other cloud provider in this repo: real endpoint + key, injectable
transport, and every failure mode (missing key, bad credentials, network
down, non-2xx, or a 200 with an empty body) raises a distinct, typed
error - a 200 response with zero audio bytes is exactly the kind of
"looks like success but isn't" failure §0.2 exists to prevent.
"""
from __future__ import annotations

import os
from typing import Any, Protocol

import httpx

from jarvis.speech.tts.base import SynthesisResult


class TTSProviderError(Exception):
    """Base for all TTS-provider failures. Always carries a real cause."""


class TTSAuthError(TTSProviderError):
    """API key missing or rejected (401/403)."""


class TTSUnavailableError(TTSProviderError):
    """Network failure, timeout, non-2xx, or an empty/malformed audio body."""


class TTSHttpTransport(Protocol):
    async def post(
        self, url: str, *, headers: dict[str, str], content: bytes
    ) -> httpx.Response: ...


class HttpxTTSTransport:
    """Real transport used in production."""

    def __init__(self, timeout_s: float = 30.0):
        self._timeout_s = timeout_s

    async def post(self, url: str, *, headers: dict[str, str], content: bytes) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.post(url, headers=headers, content=content)


def _build_ssml(text: str, voice: str, lang: str) -> str:
    escaped = (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )
    return (
        f'<speak version="1.0" xml:lang="{lang}">'
        f'<voice name="{voice}">{escaped}</voice></speak>'
    )


class AzureEdgeTTSProvider:
    """
    Real TTS API client (Azure Cognitive Services Speech REST endpoint).

    Requires `JARVIS_TTS_API_KEY` in the environment. Raises on a missing
    key rather than silently degrading - same rule as every other cloud
    provider in this repo.
    """

    tier = "cloud"

    def __init__(
        self,
        name: str = "edge-tts-neural",
        region: str = "eastus",
        voice: str = "en-US-JennyNeural",
        lang: str = "en-US",
        output_format: str = "audio-16khz-32kbitrate-mono-mp3",
        api_key: str | None = None,
        api_key_env: str = "JARVIS_TTS_API_KEY",
        transport: TTSHttpTransport | None = None,
    ):
        self.name = name
        self._voice = voice
        self._lang = lang
        self._output_format = output_format
        self._api_url = f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1"
        self._api_key = api_key if api_key is not None else os.environ.get(api_key_env)
        self._transport = transport or HttpxTTSTransport()

    async def synthesize(self, text: str, **kwargs: Any) -> SynthesisResult:
        if not self._api_key:
            raise TTSAuthError(f"no API key configured for cloud TTS provider '{self.name}'")

        ssml = _build_ssml(text, voice=self._voice, lang=self._lang)

        try:
            response = await self._transport.post(
                self._api_url,
                headers={
                    "Ocp-Apim-Subscription-Key": self._api_key,
                    "Content-Type": "application/ssml+xml",
                    "X-Microsoft-OutputFormat": self._output_format,
                },
                content=ssml.encode("utf-8"),
            )
        except httpx.HTTPError as exc:
            raise TTSUnavailableError(f"network error calling '{self.name}': {exc}") from exc

        if response.status_code in (401, 403):
            raise TTSAuthError(f"'{self.name}' rejected credentials: HTTP {response.status_code}")
        if response.status_code != 200:
            raise TTSUnavailableError(
                f"'{self.name}' returned HTTP {response.status_code}: {response.text[:200]}"
            )

        audio = response.content
        if not audio:
            # A 200 with no bytes is the failure mode §0.2 exists to catch -
            # never treat this as a successful (if silent) synthesis.
            raise TTSUnavailableError(f"'{self.name}' returned HTTP 200 with an empty audio body")

        return SynthesisResult(
            audio=audio, provider_name=self.name, tier="cloud", audio_format=self._output_format
        )
