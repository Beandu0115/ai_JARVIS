"""
LCM (Latent Consistency Model) provider base types (Master Prompt §4.1).

"Fast image generation - optional/creative tier." Same hybrid seam as
VLM/SAM (§4.1): an `LCMProvider` turns a text prompt into a real generated
image; the router (vision/router/lcm_router.py) only ever talks to
providers through this interface.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass
class GeneratedImage:
    image_bytes: bytes
    provider_name: str
    tier: str  # "cloud" | "local"
    mime_type: str = "image/png"
    degraded: bool = False  # True if this came from an automatic fallback


class LCMProvider(Protocol):
    name: str
    tier: str  # "cloud" | "local"

    async def generate(self, prompt: str, **kwargs: Any) -> GeneratedImage: ...
