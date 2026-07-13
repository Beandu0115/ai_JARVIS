"""
STT provider base types (Master Prompt §7).

An STTProvider is anything that can turn raw audio bytes into text: a
cloud API (Groq-Whisper) or a local model (offline Whisper). The
STTRouter (mirrors §4.2's ModelRouter) only ever talks to providers
through this interface.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass
class TranscriptionResult:
    text: str
    provider_name: str
    tier: str  # "cloud" | "local"
    degraded: bool = False  # True if this came from an automatic fallback
    language: str | None = None


class STTProvider(Protocol):
    name: str
    tier: str  # "cloud" | "local"

    async def transcribe(self, audio: bytes, **kwargs: Any) -> TranscriptionResult: ...
