"""
Model Compare tool (Master Prompt Phase 27, §25).

A read-only UI/CLI surface that sends the same prompt to N configured
models via the existing `ModelRouter` (§4) and displays responses blind
(labels hidden until revealed) - pure UX over existing routing, no new
model-calling logic, same "discovery UX on top of what already exists"
shape as Phase 15's cookbook.

Every model is called through `ModelRouter.route(prompt, model=name)` -
the exact same explicit-routing path (`_route_explicit`) a person already
gets from the model switcher elsewhere in this codebase, never a second,
compare-tool-specific way of calling a provider. This module's only job
is fan-out + per-pane failure isolation + blind-label bookkeeping.
"""
from __future__ import annotations

import asyncio
import logging
import random
import string
from dataclasses import dataclass
from typing import Any

from jarvis.models.router.model_router import ModelNotFoundError, ModelRouter, ModelUnavailableError

logger = logging.getLogger("jarvis.models.compare")


@dataclass
class ComparePane:
    model: str
    ok: bool
    text: str | None = None
    tier: str | None = None
    degraded: bool = False
    error: str | None = None


class ModelCompareTool:
    def __init__(self, router: ModelRouter):
        self._router = router

    async def compare(self, prompt: str, models: list[str] | None = None, **kwargs: Any) -> list[ComparePane]:
        """Fans out to every requested model (or every registered model,
        if `models` is omitted) concurrently. One model's failure never
        blanks the whole comparison (§0.2, same principle as the
        Planner's one-failing-subtask rule, §6) - `asyncio.gather` with
        per-pane try/except, never `return_exceptions=True` propagating a
        bare exception object into the result list untyped."""
        targets = models if models is not None else [status.name for status in self._router.list_models()]
        if not targets:
            logger.warning("model compare requested with zero available models")
            return []
        return list(await asyncio.gather(*(self._compare_one(prompt, name, **kwargs) for name in targets)))

    async def _compare_one(self, prompt: str, model: str, **kwargs: Any) -> ComparePane:
        try:
            response = await self._router.route(prompt, model=model, **kwargs)
        except (ModelNotFoundError, ModelUnavailableError) as exc:
            logger.warning("model compare pane failed model=%s error=%s", model, exc)
            return ComparePane(model=model, ok=False, error=str(exc))
        except Exception as exc:
            # Anything else unexpected still degrades to a typed pane
            # error, never an exception that kills every other pane's
            # `asyncio.gather` result along with it.
            logger.exception("model compare pane raised unexpectedly model=%s", model)
            return ComparePane(model=model, ok=False, error=f"unexpected error: {exc}")

        return ComparePane(model=model, ok=True, text=response.text, tier=response.tier, degraded=response.degraded)


def blind_label(panes: list[ComparePane]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Shuffles pane order and replaces each real model name with an
    opaque label ('Model A', 'Model B', ...) for blind display - the
    mapping is returned separately so a caller can reveal it on demand
    (a button press, a `--reveal` CLI flag) without ever having sent the
    real names to the render in the first place. Order is shuffled too.
    Names, not results, are hidden: a failed pane still shows its typed
    error under its blind label, exactly as a healthy pane shows its
    text - blind comparison must not also hide which panes failed."""
    shuffled = list(panes)
    random.shuffle(shuffled)
    labels = list(string.ascii_uppercase[: len(shuffled)]) if len(shuffled) <= 26 else [
        str(i + 1) for i in range(len(shuffled))
    ]
    blind_panes: list[dict[str, Any]] = []
    reveal_map: dict[str, str] = {}
    for label, pane in zip(labels, shuffled):
        blind_name = f"Model {label}"
        reveal_map[blind_name] = pane.model
        blind_panes.append(
            {
                "label": blind_name,
                "ok": pane.ok,
                "text": pane.text,
                "tier": pane.tier,
                "degraded": pane.degraded,
                "error": pane.error,
            }
        )
    return blind_panes, reveal_map
