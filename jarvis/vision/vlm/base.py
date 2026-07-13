"""
VLM provider base types (Master Prompt §4.1, §7-style hybrid pattern applied
to vision).

A VLMProvider is anything that can turn a screenshot/image plus a prompt
into a grounded answer: a cloud vision API or a local model (offline
LLaVA/Moondream/etc). Feeds LAM and the router (§4.1); later, the
Vision/Automation Agent (§5, Phase 7) calls this through the same seam.
The VLMRouter (mirrors §4.2's ModelRouter / Phase 4's STTRouter) only ever
talks to providers through this interface.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass
class VisionResult:
    text: str
    provider_name: str
    tier: str  # "cloud" | "local"
    degraded: bool = False  # True if this came from an automatic fallback


class VLMProvider(Protocol):
    name: str
    tier: str  # "cloud" | "local"

    async def analyze(self, image: bytes, prompt: str = "Describe this screen.", **kwargs: Any) -> VisionResult: ...
