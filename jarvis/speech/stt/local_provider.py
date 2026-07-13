"""
Local STT provider (Master Prompt §7) - the offline fallback tier.

`LocalWhisperProvider` wraps a pluggable `LocalSTTBackend`. The backend
shipped here (`TemplateLocalSTTBackend`) is intentionally minimal - NOT a
real local Whisper integration. Wiring an actual local model (whisper.cpp,
faster-whisper, etc.) is later-phase work; what matters for Phase 4 is the
*shape*: local transcription has zero network dependency and is always
callable, so the router's automatic fallback has something real to fall
back to today, same pattern as `LocalModelProvider` (Phase 3).
"""
from __future__ import annotations

from typing import Any, Protocol

from jarvis.speech.stt.base import TranscriptionResult


class LocalSTTBackend(Protocol):
    async def transcribe_bytes(self, audio: bytes, **kwargs: Any) -> str: ...


class TemplateLocalSTTBackend:
    """Deterministic, zero-dependency placeholder backend."""

    async def transcribe_bytes(self, audio: bytes, **kwargs: Any) -> str:
        return f"[local-fallback STT, no cloud model available] ({len(audio)} bytes of audio)"


class LocalWhisperProvider:
    tier = "local"

    def __init__(self, name: str = "local-whisper-default", backend: LocalSTTBackend | None = None):
        self.name = name
        self._backend = backend or TemplateLocalSTTBackend()

    async def transcribe(
        self, audio: bytes, language: str | None = None, **kwargs: Any
    ) -> TranscriptionResult:
        text = await self._backend.transcribe_bytes(audio, language=language, **kwargs)
        return TranscriptionResult(
            text=text, provider_name=self.name, tier="local", language=language
        )
