"""
Local VLM provider (Master Prompt §4.1) - the offline fallback tier.

`LocalVLMProvider` wraps a pluggable `LocalVLMBackend`. The backend shipped
here (`TemplateLocalVLMBackend`) is intentionally minimal - NOT a real
local vision-model integration. Wiring an actual local model (LLaVA,
Moondream, etc. via llama.cpp/Ollama) is later work; what matters for
Phase 5 is the *shape*: local analysis has zero network dependency and is
always callable, so the router's automatic fallback has something real to
fall back to today, same pattern as `LocalModelProvider` (Phase 3) and
`LocalWhisperProvider` (Phase 4).
"""
from __future__ import annotations

from typing import Any, Protocol

from jarvis.vision.vlm.base import VisionResult


class LocalVLMBackend(Protocol):
    async def analyze_bytes(self, image: bytes, prompt: str, **kwargs: Any) -> str: ...


class TemplateLocalVLMBackend:
    """Deterministic, zero-dependency placeholder backend."""

    async def analyze_bytes(self, image: bytes, prompt: str, **kwargs: Any) -> str:
        return f"[local-fallback VLM, no cloud model available] ({len(image)} bytes of image; prompt='{prompt[:100]}')"


class LocalVLMProvider:
    tier = "local"

    def __init__(self, name: str = "local-vlm-default", backend: LocalVLMBackend | None = None):
        self.name = name
        self._backend = backend or TemplateLocalVLMBackend()

    async def analyze(self, image: bytes, prompt: str = "Describe this screen.", **kwargs: Any) -> VisionResult:
        text = await self._backend.analyze_bytes(image, prompt, **kwargs)
        return VisionResult(text=text, provider_name=self.name, tier="local")
