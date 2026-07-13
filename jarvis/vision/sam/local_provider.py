"""
Local SAM provider (Master Prompt §4.1) - the offline fallback tier.

`LocalSAMProvider` wraps a pluggable `LocalSAMBackend`. The backend
shipped here (`TemplateLocalSAMBackend`) is intentionally minimal - NOT a
real local Segment Anything integration. Wiring an actual local model
(segment-anything / MobileSAM / etc, run on-device) is later work; what
matters for Phase 5 is the *shape*: local segmentation has zero network
dependency and is always callable, so the router's automatic fallback has
something real to fall back to today.

Unlike the VLM local fallback (which returns descriptive text), the
template backend here always returns exactly one region covering the
whole image - a deterministic, never-empty placeholder so downstream
callers (LAM, Vision/Automation Agent) always have at least a coarse
selectable region even in fully offline/degraded mode.
"""
from __future__ import annotations

from typing import Any, Protocol

from jarvis.vision.sam.base import Region, SegmentationResult


class LocalSAMBackend(Protocol):
    async def segment_bytes(self, image: bytes, **kwargs: Any) -> list[Region]: ...


class TemplateLocalSAMBackend:
    """Deterministic, zero-dependency placeholder backend."""

    async def segment_bytes(self, image: bytes, **kwargs: Any) -> list[Region]:
        # No real dimensions available without decoding the image (a
        # dependency this placeholder deliberately avoids) - a normalized
        # (0,0,1,1) "whole image" bbox is a well-understood convention for
        # "everything, until a real model narrows it down."
        return [Region(bbox=(0.0, 0.0, 1.0, 1.0), score=1.0, label="whole_image_fallback")]


class LocalSAMProvider:
    tier = "local"

    def __init__(self, name: str = "local-sam-default", backend: LocalSAMBackend | None = None):
        self.name = name
        self._backend = backend or TemplateLocalSAMBackend()

    async def segment(self, image: bytes, **kwargs: Any) -> SegmentationResult:
        regions = await self._backend.segment_bytes(image, **kwargs)
        return SegmentationResult(regions=regions, provider_name=self.name, tier="local")
