"""
Speech Pipeline (Master Prompt §7) - Phase 4, both halves.

`STTRouter` (cloud-preferred/Groq-Whisper, local-fallback/offline Whisper)
and `TTSRouter` (cloud-preferred/Edge-TTS via Azure Speech, local-fallback/
offline Kokoro-ONNX) share the exact same hybrid-switch pattern as
`jarvis.models.router.ModelRouter` (§4.2): AUTOMATIC mode falls back to
local and marks results `degraded=True` (logged, never silent - §0.2);
EXPLICIT mode never silently swaps a caller's chosen provider for another.
"""
from __future__ import annotations

from jarvis.speech.router.stt_router import STTModelNotFoundError, STTRouter, STTUnavailableAllTiersError
from jarvis.speech.router.tts_router import TTSModelNotFoundError, TTSRouter, TTSUnavailableAllTiersError
from jarvis.speech.stt.base import STTProvider, TranscriptionResult
from jarvis.speech.stt.cloud_provider import (
    GroqWhisperProvider,
    STTAuthError,
    STTProviderError,
    STTUnavailableError,
)
from jarvis.speech.stt.local_provider import LocalWhisperProvider
from jarvis.speech.tts.base import SynthesisResult, TTSProvider
from jarvis.speech.tts.cloud_provider import (
    AzureEdgeTTSProvider,
    TTSAuthError,
    TTSProviderError,
    TTSUnavailableError,
)
from jarvis.speech.tts.local_provider import LocalKokoroTTSProvider

__all__ = [
    "STTProvider",
    "TranscriptionResult",
    "GroqWhisperProvider",
    "STTAuthError",
    "STTProviderError",
    "STTUnavailableError",
    "LocalWhisperProvider",
    "STTRouter",
    "STTModelNotFoundError",
    "STTUnavailableAllTiersError",
    "TTSProvider",
    "SynthesisResult",
    "AzureEdgeTTSProvider",
    "TTSAuthError",
    "TTSProviderError",
    "TTSUnavailableError",
    "LocalKokoroTTSProvider",
    "TTSRouter",
    "TTSModelNotFoundError",
    "TTSUnavailableAllTiersError",
]
