"""
TTS provider base types (Master Prompt §7).

A TTSProvider is anything that can turn text into audio bytes: a cloud
API (Azure Cognitive Services Speech - the officially-keyed REST service
behind the "Edge-TTS" voices named in §7) or a local model (Kokoro-ONNX
offline). The TTSRouter (mirrors STTRouter/ModelRouter) only ever talks
to providers through this interface.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass
class SynthesisResult:
    audio: bytes
    provider_name: str
    tier: str  # "cloud" | "local"
    audio_format: str
    degraded: bool = False  # True if this came from an automatic fallback


class TTSProvider(Protocol):
    name: str
    tier: str  # "cloud" | "local"

    async def synthesize(self, text: str, **kwargs: Any) -> SynthesisResult: ...
