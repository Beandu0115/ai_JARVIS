"""
Model provider base types (Master Prompt §4.1).

A ModelProvider is anything that can turn a prompt into a response: a
cloud API, a local model, or a future specialist (VLM/SLM/etc). The
router (§4.2) only ever talks to providers through this interface -
never a bespoke per-provider call embedded in agent code.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass
class ModelResponse:
    text: str
    model_name: str
    tier: str  # "cloud" | "local"
    degraded: bool = False  # True if this response came from an automatic fallback


class ModelProvider(Protocol):
    name: str
    tier: str  # "cloud" | "local"

    async def generate(self, prompt: str, **kwargs: Any) -> ModelResponse: ...
