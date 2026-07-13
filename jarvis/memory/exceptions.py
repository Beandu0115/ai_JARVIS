"""
Typed exceptions for `jarvis.memory` (Master Prompt §0.2 applied to Phase 12).

Every one of these exists because a bare `KeyError`/`ValueError` or a
silently-returned `None`/`[]` would hide exactly the failure mode §0.2
warns about. Callers are expected to catch these specifically, never a
bare `except Exception`.
"""
from __future__ import annotations


class MemoryStoreCorruptedError(Exception):
    """Both the primary and backup on-disk snapshots are unusable.

    Mirrors `jarvis.rag.vector_store.VectorStoreCorruptedError` exactly -
    `MemoryStore` delegates its persistence to `LocalVectorStore` and
    re-raises this typed wrapper rather than leaking the RAG-layer
    exception type into memory-layer callers.
    """


class MemoryRecordNotFoundError(Exception):
    """Raised by `MemoryStore.forget()` when the given id was never
    remembered (or was already forgotten). Distinguished from "nothing
    matched a recall query", which is a legitimate empty list, not this."""


class SkillsRegistryCorruptedError(Exception):
    """Both the primary and backup skill-metadata snapshots are unusable."""


class SkillNotFoundError(Exception):
    """Raised when a skill id/family id is referenced but does not exist,
    or exists only as a superseded (non-head) version where a head was
    required."""


class SkillVersionConflictError(Exception):
    """Raised by `SkillsRegistry.refine()` when asked to refine a version
    that is not the current head of its family - i.e. someone already
    superseded it. Refining always forks from the current head, never
    from a stale version, so this can never silently create a second,
    divergent head."""
