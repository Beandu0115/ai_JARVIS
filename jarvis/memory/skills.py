"""
`SkillsRegistry` (Master Prompt §21, Phase 12) - the "self-evolving
Skills" feature, built bulletproof rather than "vibe-coded": a skill is
never edited in place. `refine()` always creates a new version, marks the
previous one `superseded`, and links both directions
(`predecessor_id`/`superseded_by`) - so `history()` can always show a
complete, honest lineage of what an agent used to do versus what it does
now, instead of a single mutable blob that silently drifted.

**Matching is hybrid, not dense-only** (same §8.1 reasoning as RAG/
`MemoryStore`): an exact, case-insensitive name lookup always finds a
skill by its literal name even when the semantic embedding of a short
name would be unreliable; `match()` additionally does a semantic search
over `"{name}: {description}"` for fuzzier queries. Only `active` (head)
versions are ever matched or returned by `match()` - a superseded version
is history, not something a planner should pick up and use again.

**Persistence**: a single JSON metadata file is the one source of truth
(atomic write + rotating backup, identical pattern to
`jarvis.rag.vector_store.LocalVectorStore.snapshot`/`load`). The semantic
index is never itself persisted - it is cheap to rebuild from the
metadata's `name`/`description` fields on `load()`, which means there is
no second file that could ever drift out of sync with the first.
"""
from __future__ import annotations

import json
import logging
import shutil
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

from jarvis.memory.exceptions import (
    SkillNotFoundError,
    SkillsRegistryCorruptedError,
    SkillVersionConflictError,
)
from jarvis.rag.embeddings import Embedder, HashingEmbedder
from jarvis.rag.vector_store import LocalVectorStore

logger = logging.getLogger("jarvis.memory.skills")

SkillStatus = Literal["active", "superseded"]


@dataclass
class SkillVersion:
    id: str
    family_id: str
    version: int
    name: str
    description: str
    steps: list[str]
    status: SkillStatus = "active"
    success_count: int = 0
    failure_count: int = 0
    created_at: float = field(default_factory=time.time)
    predecessor_id: str | None = None
    superseded_by: str | None = None
    refine_reason: str | None = None


class SkillsRegistry:
    def __init__(self, embedder: Embedder | None = None):
        self.embedder = embedder or HashingEmbedder()
        self._versions: dict[str, SkillVersion] = {}
        self._heads: dict[str, str] = {}  # family_id -> current head version id
        self._index = LocalVectorStore(embedder=self.embedder)

    # -- write path --------------------------------------------------------

    def register(self, name: str, description: str, steps: list[str]) -> SkillVersion:
        """Create a brand-new skill family at version 1."""
        family_id = uuid.uuid4().hex
        version = SkillVersion(
            id=uuid.uuid4().hex,
            family_id=family_id,
            version=1,
            name=name,
            description=description,
            steps=list(steps),
        )
        self._store_version(version)
        logger.info("skill registered family=%s name=%s", family_id, name)
        return version

    def refine(self, skill_id: str, *, steps: list[str], reason: str) -> SkillVersion:
        """Fork a new version from the *current head* of `skill_id`'s
        family. Raises `SkillNotFoundError` if `skill_id` is unknown, and
        `SkillVersionConflictError` if `skill_id` is not the current head
        (i.e. it was already refined by something else) - refining always
        forks from the live head, never from a stale snapshot, so two
        divergent heads for the same family can never be created."""
        old = self._versions.get(skill_id)
        if old is None:
            raise SkillNotFoundError(skill_id)
        if self._heads.get(old.family_id) != skill_id:
            raise SkillVersionConflictError(
                f"{skill_id} is not the current head of family {old.family_id}; "
                f"current head is {self._heads.get(old.family_id)!r}"
            )

        new = SkillVersion(
            id=uuid.uuid4().hex,
            family_id=old.family_id,
            version=old.version + 1,
            name=old.name,
            description=old.description,
            steps=list(steps),
            predecessor_id=old.id,
            refine_reason=reason,
        )
        old.status = "superseded"
        old.superseded_by = new.id
        self._index.delete(old.id)
        self._store_version(new)
        logger.info(
            "skill refined family=%s old=%s new=%s reason=%s",
            old.family_id, old.id, new.id, reason,
        )
        return new

    def record_outcome(self, skill_id: str, *, success: bool) -> SkillVersion:
        """Update usage stats on an existing version in place - this is
        bookkeeping, not a content change, so it deliberately does *not*
        bump the version or touch `steps`/`description` (only `refine()`
        does that)."""
        version = self._versions.get(skill_id)
        if version is None:
            raise SkillNotFoundError(skill_id)
        if success:
            version.success_count += 1
        else:
            version.failure_count += 1
        return version

    # -- read path -----------------------------------------------------------

    def match(self, query: str, *, top_k: int = 3) -> list[tuple[SkillVersion, float]]:
        """Active-version-only lookup: exact case-insensitive name match
        first (score 1.0, always first), then semantic search over the
        remaining active skills."""
        results: list[tuple[SkillVersion, float]] = []
        seen: set[str] = set()

        query_norm = query.strip().lower()
        for head_id in self._heads.values():
            version = self._versions[head_id]
            if version.name.strip().lower() == query_norm:
                results.append((version, 1.0))
                seen.add(version.id)

        for rec, score in self._index.search(query, top_k=top_k + len(seen)):
            if rec.id in seen:
                continue
            version = self._versions.get(rec.id)
            if version is None or version.status != "active":
                continue
            results.append((version, score))
            seen.add(version.id)

        return results[:top_k]

    def get(self, skill_id: str) -> SkillVersion:
        version = self._versions.get(skill_id)
        if version is None:
            raise SkillNotFoundError(skill_id)
        return version

    def history(self, family_id: str) -> list[SkillVersion]:
        """Full lineage for a family, oldest version first. Empty list if
        the family never existed - callers that need to distinguish "no
        such family" from "family with zero versions" (impossible in this
        design, but kept honest) should check `family_id in registry`."""
        versions = [v for v in self._versions.values() if v.family_id == family_id]
        return sorted(versions, key=lambda v: v.version)

    def __contains__(self, family_id: str) -> bool:
        return family_id in self._heads

    def __len__(self) -> int:
        return len(self._versions)

    def active_count(self) -> int:
        """Number of distinct skill families with a live (active) head -
        the public equivalent of `len(self._heads)`, so callers like the
        dashboard (§11) never need to reach into a private attribute."""
        return len(self._heads)

    def _store_version(self, version: SkillVersion) -> None:
        self._versions[version.id] = version
        self._heads[version.family_id] = version.id
        self._index.upsert(
            record_id=version.id,
            text=f"{version.name}: {version.description}",
            source=version.family_id,
            chunk_type="skill",
        )

    # -- persistence: atomic write + rotating backup, same pattern as
    # LocalVectorStore.snapshot/load (§6 redundancy applied to skills) -----

    def snapshot(self, path: str | Path) -> None:
        path = Path(path)
        if path.exists():
            shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))

        payload = {"versions": [asdict(v) for v in self._versions.values()]}
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(payload), encoding="utf-8")
        tmp_path.replace(path)
        logger.info("skills registry snapshot written path=%s versions=%d", path, len(self._versions))

    @classmethod
    def load(cls, path: str | Path, embedder: Embedder | None = None) -> "SkillsRegistry":
        path = Path(path)
        registry = cls(embedder=embedder)
        try:
            registry._load_from_file(path)
            return registry
        except (FileNotFoundError, SkillsRegistryCorruptedError) as primary_exc:
            backup_path = path.with_suffix(path.suffix + ".bak")
            logger.warning(
                "skills registry primary snapshot unusable path=%s error=%s - trying backup %s",
                path, primary_exc, backup_path,
            )
            registry = cls(embedder=embedder)
            try:
                registry._load_from_file(backup_path)
                logger.info("skills registry recovered from backup path=%s", backup_path)
                return registry
            except (FileNotFoundError, SkillsRegistryCorruptedError) as backup_exc:
                raise SkillsRegistryCorruptedError(
                    f"both primary ({path}) and backup ({backup_path}) skill snapshots are "
                    f"unusable: primary={primary_exc}, backup={backup_exc}"
                ) from backup_exc

    def _load_from_file(self, path: Path) -> None:
        if not path.exists():
            raise FileNotFoundError(str(path))
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            for item in raw["versions"]:
                version = SkillVersion(**item)
                self._versions[version.id] = version
                if version.status == "active":
                    self._heads[version.family_id] = version.id
                    self._index.upsert(
                        record_id=version.id,
                        text=f"{version.name}: {version.description}",
                        source=version.family_id,
                        chunk_type="skill",
                    )
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise SkillsRegistryCorruptedError(f"malformed skills snapshot at {path}: {exc}") from exc
