"""
SAM (Segment Anything Model) provider base types (Master Prompt §4.1).

Distinct from the VLM: a SAMProvider doesn't describe an image, it segments
one - turning a screenshot into a list of discrete regions (bounding box +
confidence score, optionally a label) that the Vision/Automation Agent
(§5, Phase 7) and LAM use for UI element selection ("click the third
region"), not free-text description. Same hybrid seam as everything else
in §4.1: the SAMRouter (mirrors VLMRouter/STTRouter) only ever talks to
providers through this interface.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class Region:
    bbox: tuple[float, float, float, float]  # (x, y, width, height), in pixels
    score: float
    label: str | None = None


@dataclass
class SegmentationResult:
    regions: list[Region] = field(default_factory=list)
    provider_name: str = ""
    tier: str = ""  # "cloud" | "local"
    degraded: bool = False  # True if this came from an automatic fallback


class SAMProvider(Protocol):
    name: str
    tier: str  # "cloud" | "local"

    async def segment(self, image: bytes, **kwargs: Any) -> SegmentationResult: ...
