"""
Local LCM provider (Master Prompt §4.1) - the offline fallback tier.

`LocalLCMProvider` wraps a pluggable `LocalLCMBackend`. The backend
shipped here (`TemplateLocalLCMBackend`) is intentionally minimal - NOT a
real local Latent Consistency Model integration. Wiring an actual one
(a distilled/quantized LCM checkpoint run on-device) is later work; what
matters for Phase 9 is the *shape*: local image generation has zero
network dependency and is always callable, so the router's automatic
fallback has something real to fall back to today, not a TODO or an
empty byte string.

The placeholder returns a real, valid, decodable 1x1 transparent PNG
(same "genuinely valid, just visually trivial" idea as the TTS local
fallback's real-but-silent WAV file, Phase 4) - never `b""`, which would
be indistinguishable from a bug (§0.2).
"""
from __future__ import annotations

import base64
from typing import Any, Protocol

from jarvis.vision.lcm.base import GeneratedImage

# A real, valid, 1x1 transparent PNG - decodes and opens cleanly in any
# image viewer/library, it is just visually trivial (single pixel).
_PLACEHOLDER_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class LocalLCMBackend(Protocol):
    async def generate_bytes(self, prompt: str, **kwargs: Any) -> bytes: ...


class TemplateLocalLCMBackend:
    """Deterministic, zero-dependency placeholder backend."""

    async def generate_bytes(self, prompt: str, **kwargs: Any) -> bytes:
        return base64.b64decode(_PLACEHOLDER_PNG_B64)


class LocalLCMProvider:
    tier = "local"

    def __init__(self, name: str = "local-lcm-default", backend: LocalLCMBackend | None = None):
        self.name = name
        self._backend = backend or TemplateLocalLCMBackend()

    async def generate(self, prompt: str, **kwargs: Any) -> GeneratedImage:
        image_bytes = await self._backend.generate_bytes(prompt, **kwargs)
        return GeneratedImage(image_bytes=image_bytes, provider_name=self.name, tier="local")
