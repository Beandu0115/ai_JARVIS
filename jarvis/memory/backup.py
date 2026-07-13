"""
Backup scheduling + schema versioning (Master Prompt §22.11, Phase 13).

Production-readiness gap this closes: `MemoryStore`/`SkillsRegistry`
(Phase 12, §21) persist via `LocalVectorStore`'s single rotating
primary+`.bak` snapshot — good crash-safety, but no *history*: an
accidental `forget()` of the wrong record, or a bad `refine()`, is
unrecoverable one write later once the `.bak` itself gets overwritten.
There was also no version marker on the snapshot format at all, so a
future change to `VectorRecord`'s shape (§21) would have no way to detect
"this file predates the change" and no migration path — it would either
crash opaquely or, worse, silently misread old data (§0.2).

Two independent, intentionally simple additions, matching §21's own
"reuse what's already bulletproof" rule rather than inventing new
persistence tech:

  - `BackupScheduler` — periodically calls a caller-supplied `snapshot_fn`
    (typically `MemoryStore.snapshot` / `SkillsRegistry.snapshot`) into a
    *timestamped*, retained directory of backups, independent of and in
    addition to the existing primary/`.bak` pair. Pure wrapper: it knows
    nothing about the snapshot file's internal format.
  - `write_version_marker` / `check_version_marker` — a tiny sidecar
    `<snapshot>.version` file recording `SCHEMA_VERSION`. Not embedded in
    the snapshot file itself, specifically so it never touches
    `LocalVectorStore`'s already-tested serialization format (§0.1: no
    existing test's expectations change).
"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Callable

logger = logging.getLogger("jarvis.memory.backup")

# Bump this and add a migration function to `MIGRATIONS` (keyed by the
# version being migrated *from*) whenever a Phase changes what a snapshot
# file means, per §21/§0.11's "stale metadata nobody trusts" rule applied
# to data files instead of docs.
SCHEMA_VERSION = 1


class SchemaVersionMismatchError(Exception):
    """Raised when a snapshot's recorded version has no registered
    migration path to `SCHEMA_VERSION` - never silently read as if it
    matched (§0.2)."""

    def __init__(self, found: int, expected: int):
        self.found = found
        self.expected = expected
        super().__init__(
            f"snapshot schema version {found} has no migration path to {expected}"
        )


def _version_marker_path(snapshot_path: str | Path) -> Path:
    return Path(str(snapshot_path) + ".version")


def write_version_marker(snapshot_path: str | Path, version: int = SCHEMA_VERSION) -> None:
    _version_marker_path(snapshot_path).write_text(str(version), encoding="utf-8")


def check_version_marker(snapshot_path: str | Path, expected: int = SCHEMA_VERSION) -> int:
    """Returns the found version. A missing marker is treated as version 1
    (every snapshot written before this module existed) rather than an
    error, so upgrading to Phase 13 never breaks an existing Phase 12
    install's data on first load."""
    marker = _version_marker_path(snapshot_path)
    if not marker.exists():
        return 1
    found = int(marker.read_text(encoding="utf-8").strip())
    if found > expected:
        raise SchemaVersionMismatchError(found, expected)
    return found


class BackupScheduler:
    """Periodic, retained, timestamped backups on top of whatever
    single-file snapshot mechanism the store already has. `start()`/
    `stop()` mirror the async lifecycle every other long-running piece of
    this codebase uses (`boot.bootstrap.ServiceRegistry`) so it composes
    directly into `boot/app.py`'s service list."""

    def __init__(
        self,
        *,
        snapshot_fn: Callable[[Path], None],
        backup_dir: str | Path,
        interval_s: float = 3600.0,
        keep: int = 10,
        prefix: str = "backup",
    ) -> None:
        self._snapshot_fn = snapshot_fn
        self._backup_dir = Path(backup_dir)
        self._interval_s = interval_s
        self._keep = keep
        self._prefix = prefix
        self._task: asyncio.Task[None] | None = None

    def run_once(self) -> Path:
        self._backup_dir.mkdir(parents=True, exist_ok=True)
        timestamp = time.strftime("%Y%m%dT%H%M%S")
        path = self._backup_dir / f"{self._prefix}-{timestamp}.snapshot"
        self._snapshot_fn(path)
        write_version_marker(path)
        logger.info("backup written path=%s", path)
        self._prune()
        return path

    def _prune(self) -> None:
        backups = sorted(self._backup_dir.glob(f"{self._prefix}-*.snapshot"))
        # `backups[:excess]` with a *negative* excess is a real Python
        # footgun — e.g. `[a, b][: -1]` deletes `a`, even though "2 files,
        # keep 3" should prune nothing at all. Clamp to zero explicitly
        # rather than relying on slice semantics to do the right thing.
        excess = max(0, len(backups) - self._keep)
        for old in backups[:excess]:
            old.unlink(missing_ok=True)
            _version_marker_path(old).unlink(missing_ok=True)
            logger.info("pruned old backup path=%s", old)

    def list_backups(self) -> list[Path]:
        if not self._backup_dir.exists():
            return []
        return sorted(self._backup_dir.glob(f"{self._prefix}-*.snapshot"))

    async def start(self) -> None:
        if self._task is not None:
            return

        async def _loop() -> None:
            while True:
                try:
                    self.run_once()
                except Exception:
                    logger.exception("scheduled backup failed")
                await asyncio.sleep(self._interval_s)

        self._task = asyncio.create_task(_loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
