"""
Local TTS provider (Master Prompt §7) - the offline fallback tier.

`LocalKokoroTTSProvider` wraps a pluggable `LocalTTSBackend`. The backend
shipped here (`TemplateLocalTTSBackend`) is intentionally minimal - NOT a
real Kokoro-ONNX integration. Wiring an actual local model (kokoro-onnx +
onnxruntime) is later-phase work; what matters for Phase 4 is the *shape*:
local synthesis has zero network dependency, always produces real (if
placeholder) audio bytes, and is always callable, so the router's
automatic fallback has something real to fall back to today - same
pattern as `LocalModelProvider` and `LocalWhisperProvider`.
"""
from __future__ import annotations

import struct
from typing import Any, Protocol

from jarvis.speech.tts.base import SynthesisResult


class LocalTTSBackend(Protocol):
    async def synthesize_bytes(self, text: str, **kwargs: Any) -> bytes: ...


def _silent_wav(duration_s: float = 0.5, sample_rate: int = 16000) -> bytes:
    """Builds a minimal, valid, silent WAV file - real (parseable) audio
    bytes rather than an empty placeholder, so downstream code that expects
    playable audio never receives zero bytes even in degraded mode."""
    n_samples = int(duration_s * sample_rate)
    data = b"\x00\x00" * n_samples
    byte_rate = sample_rate * 2
    header = (
        b"RIFF"
        + struct.pack("<I", 36 + len(data))
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, sample_rate, byte_rate, 2, 16)
        + b"data"
        + struct.pack("<I", len(data))
    )
    return header + data


class TemplateLocalTTSBackend:
    """Deterministic, zero-dependency placeholder backend - returns a real,
    valid (if silent) WAV file rather than fake/empty bytes."""

    async def synthesize_bytes(self, text: str, **kwargs: Any) -> bytes:
        return _silent_wav()


class LocalKokoroTTSProvider:
    tier = "local"

    def __init__(self, name: str = "local-kokoro-default", backend: LocalTTSBackend | None = None):
        self.name = name
        self._backend = backend or TemplateLocalTTSBackend()

    async def synthesize(self, text: str, **kwargs: Any) -> SynthesisResult:
        audio = await self._backend.synthesize_bytes(text, **kwargs)
        return SynthesisResult(
            audio=audio, provider_name=self.name, tier="local", audio_format="wav"
        )
