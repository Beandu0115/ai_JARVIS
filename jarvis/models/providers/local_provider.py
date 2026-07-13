"""
Local model provider (Master Prompt §4.1) - the offline fallback tier.

`LocalModelProvider` wraps a pluggable `LocalBackend`. The backend shipped
here (`TemplateLocalBackend`) is intentionally minimal - it is NOT a real
local LLM integration. Wiring an actual local model (llama.cpp, Ollama,
etc.) is later-phase work (§4.1's LLM class local fallback, built out
alongside the SLM/VLM work in Phases 5-9). What matters for Phase 3 is the
*shape*: local generation has zero network dependency and is always
callable, so the router's automatic fallback (§4.2) has something real
to fall back to today, not a TODO.
"""
from __future__ import annotations

from typing import Any, Protocol

from jarvis.models.providers.base import ModelResponse


class LocalBackend(Protocol):
    async def complete(self, prompt: str, **kwargs: Any) -> str: ...


class TemplateLocalBackend:
    """
    Deterministic, zero-dependency placeholder backend.

    Replace with a real local-model backend (llama.cpp / Ollama / etc.)
    without changing LocalModelProvider or anything upstream of it - that's
    the point of the LocalBackend seam.
    """

    async def complete(self, prompt: str, **kwargs: Any) -> str:
        return f"[local-fallback, no cloud model available] {prompt[:200]}"


class LocalModelProvider:
    tier = "local"

    def __init__(self, name: str = "local-default", backend: LocalBackend | None = None):
        self.name = name
        self._backend = backend or TemplateLocalBackend()

    async def generate(self, prompt: str, **kwargs: Any) -> ModelResponse:
        text = await self._backend.complete(prompt, **kwargs)
        return ModelResponse(text=text, model_name=self.name, tier="local")
