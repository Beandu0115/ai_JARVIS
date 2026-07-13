"""
Local vector store (Master Prompt §6).

- **Redundant by design**: every successful snapshot writes primary first,
  then rotates the previous primary into a backup slot. A corrupted primary
  snapshot is recoverable from the backup - "a corrupted local index should
  never be unrecoverable" (§6). Per §0.9, the second copy lives on local
  disk rather than a real backend object store until a second device is
  real; swapping the snapshot target to S3-compatible storage later is a
  change to `snapshot()`/`load()` only.
- **Freshness handling**: each record carries `ingested_at` and an optional
  `expires_at` (TTL); expired records are excluded from search results.
- **Never fails silently**: a missing/corrupted snapshot raises
  `VectorStoreCorruptedError` - callers (the retriever) decide whether to
  fall back to keyword search, but this class never quietly returns an
  empty store when data existed and failed to load (§0.2).
"""
from __future__ import annotations

import json
import logging
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jarvis.rag.embeddings import Embedder, cosine_similarity

logger = logging.getLogger("jarvis.rag.vector_store")


class VectorStoreCorruptedError(Exception):
    """Raised when a snapshot file exists but can't be parsed as a valid store."""


@dataclass
class VectorRecord:
    id: str
    vector: list[float]
    text: str
    source: str
    chunk_type: str
    ingested_at: float
    expires_at: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def is_expired(self, now: float | None = None) -> bool:
        if self.expires_at is None:
            return False
        return (now if now is not None else time.time()) >= self.expires_at


class LocalVectorStore:
    """In-memory dense vector index with optional on-disk snapshot/restore."""

    def __init__(self, embedder: Embedder):
        self._embedder = embedder
        self._records: dict[str, VectorRecord] = {}

    def upsert(
        self,
        record_id: str,
        text: str,
        source: str,
        chunk_type: str,
        ttl_s: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> VectorRecord:
        now = time.time()
        record = VectorRecord(
            id=record_id,
            vector=self._embedder.embed(text),
            text=text,
            source=source,
            chunk_type=chunk_type,
            ingested_at=now,
            expires_at=(now + ttl_s) if ttl_s is not None else None,
            metadata=metadata or {},
        )
        self._records[record_id] = record
        return record

    def delete_by_source(self, source: str) -> int:
        to_delete = [rid for rid, rec in self._records.items() if rec.source == source]
        for rid in to_delete:
            del self._records[rid]
        return len(to_delete)

    def delete(self, record_id: str) -> bool:
        """Delete a single record by id (Master Prompt §21, Phase 12's
        memory layer needs per-record `forget()`, not just per-source
        bulk delete). Returns whether a record was actually removed -
        never raises on an unknown id, since "nothing to forget" is a
        legitimate, non-error outcome (§0.2: this is the documented-empty
        case, not a swallowed failure)."""
        return self._records.pop(record_id, None) is not None

    def records(self) -> list[VectorRecord]:
        """Read-only view of every stored record (Phase 12's `MemoryStore`
        rebuilds its BM25 mirror from these after `load()`, the same way
        RAGPipeline keeps a sparse mirror of whatever the dense store
        holds)."""
        return list(self._records.values())

    def search(self, query: str, top_k: int = 5) -> list[tuple[VectorRecord, float]]:
        now = time.time()
        query_vec = self._embedder.embed(query)
        scored = [
            (rec, cosine_similarity(query_vec, rec.vector))
            for rec in self._records.values()
            if not rec.is_expired(now)
        ]
        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored[:top_k]

    def __len__(self) -> int:
        return len(self._records)

    # -- persistence: primary + rotating backup (§6 redundancy) ------------

    def _to_json(self) -> dict[str, Any]:
        return {
            "records": [
                {
                    "id": r.id,
                    "vector": r.vector,
                    "text": r.text,
                    "source": r.source,
                    "chunk_type": r.chunk_type,
                    "ingested_at": r.ingested_at,
                    "expires_at": r.expires_at,
                    "metadata": r.metadata,
                }
                for r in self._records.values()
            ]
        }

    def snapshot(self, path: str | Path) -> None:
        """Write the index to `path`, rotating any existing snapshot into
        `path.bak` first so a crash mid-write never destroys the only copy."""
        path = Path(path)
        if path.exists():
            shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))

        tmp_path = path.with_suffix(path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(self._to_json()), encoding="utf-8")
        tmp_path.replace(path)
        logger.info("vector_store snapshot written path=%s records=%d", path, len(self._records))

    @classmethod
    def load(cls, path: str | Path, embedder: Embedder) -> "LocalVectorStore":
        """
        Load from `path`. On corruption, automatically falls back to the
        rotating `.bak` copy and logs a warning - only raises
        `VectorStoreCorruptedError` if *both* copies are unusable, per §6's
        "corrupted local index should never be unrecoverable".
        """
        path = Path(path)
        store = cls(embedder=embedder)

        try:
            store._load_from_file(path)
            return store
        except (FileNotFoundError, VectorStoreCorruptedError) as primary_exc:
            backup_path = path.with_suffix(path.suffix + ".bak")
            logger.warning(
                "vector_store primary snapshot unusable path=%s error=%s - trying backup %s",
                path,
                primary_exc,
                backup_path,
            )
            try:
                store._load_from_file(backup_path)
                logger.info("vector_store recovered from backup path=%s", backup_path)
                return store
            except (FileNotFoundError, VectorStoreCorruptedError) as backup_exc:
                raise VectorStoreCorruptedError(
                    f"both primary ({path}) and backup ({backup_path}) snapshots are "
                    f"unusable: primary={primary_exc}, backup={backup_exc}"
                ) from backup_exc

    def _load_from_file(self, path: Path) -> None:
        if not path.exists():
            raise FileNotFoundError(str(path))
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            for item in raw["records"]:
                self._records[item["id"]] = VectorRecord(**item)
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise VectorStoreCorruptedError(f"malformed snapshot at {path}: {exc}") from exc
