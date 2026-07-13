"""
Memory & Skills persistence layer (Master Prompt §21, Phase 12).

Two modules:
  - `store`  — `MemoryStore`: durable, cross-session, hybrid-retrieval fact
    memory (the "Odysseus-style persistent memory" feature, built entirely
    out of already-bulletproofed Phase 3 primitives - see the module
    docstring for why that's a deliberate reuse decision, not laziness).
  - `skills` — `SkillsRegistry`: versioned, self-evolving procedures. A
    skill is never edited in place; `refine()` always produces a new
    version and marks the old one superseded, so there is always a real
    audit trail of what an agent used to do versus what it does now.
"""
from __future__ import annotations

from jarvis.memory.exceptions import (
    MemoryRecordNotFoundError,
    MemoryStoreCorruptedError,
    SkillNotFoundError,
    SkillVersionConflictError,
    SkillsRegistryCorruptedError,
)
from jarvis.memory.skills import SkillsRegistry, SkillVersion
from jarvis.memory.store import MemoryRecord, MemoryStore

__all__ = [
    "MemoryStore",
    "MemoryRecord",
    "MemoryRecordNotFoundError",
    "MemoryStoreCorruptedError",
    "SkillsRegistry",
    "SkillVersion",
    "SkillNotFoundError",
    "SkillVersionConflictError",
    "SkillsRegistryCorruptedError",
]
