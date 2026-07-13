"""
Phase 13 (Master Prompt §22.11) - `BackupScheduler` and schema-version
marker tests.
"""
from __future__ import annotations

import asyncio

import pytest

from jarvis.memory.backup import (
    BackupScheduler,
    SchemaVersionMismatchError,
    check_version_marker,
    write_version_marker,
)


def test_run_once_writes_a_timestamped_backup_and_version_marker(tmp_path):
    calls = []

    def snapshot_fn(path):
        calls.append(path)
        path.write_text("snapshot-data")

    scheduler = BackupScheduler(snapshot_fn=snapshot_fn, backup_dir=tmp_path / "backups")
    path = scheduler.run_once()

    assert path.exists()
    assert path.read_text() == "snapshot-data"
    assert (path.parent / f"{path.name}.version").exists()
    assert calls == [path]


def test_prune_keeps_only_the_most_recent_n(tmp_path):
    def snapshot_fn(path):
        path.write_text("x")

    scheduler = BackupScheduler(snapshot_fn=snapshot_fn, backup_dir=tmp_path / "backups", keep=3)
    for _ in range(6):
        scheduler.run_once()
        # ensure distinct timestamps across fast successive calls
        import time

        time.sleep(1.01)

    assert len(scheduler.list_backups()) == 3


def test_list_backups_empty_when_dir_missing(tmp_path):
    scheduler = BackupScheduler(snapshot_fn=lambda p: None, backup_dir=tmp_path / "nope")
    assert scheduler.list_backups() == []


@pytest.mark.asyncio
async def test_start_stop_runs_backups_on_an_interval(tmp_path):
    calls = []

    def snapshot_fn(path):
        calls.append(path)
        path.write_text("x")

    scheduler = BackupScheduler(
        snapshot_fn=snapshot_fn, backup_dir=tmp_path / "backups", interval_s=0.05, keep=10
    )
    await scheduler.start()
    await asyncio.sleep(0.18)
    await scheduler.stop()

    assert len(calls) >= 2


@pytest.mark.asyncio
async def test_scheduled_backup_failure_does_not_kill_the_loop(tmp_path):
    attempts = {"n": 0}

    def flaky_snapshot(path):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("disk full")
        path.write_text("ok")

    scheduler = BackupScheduler(
        snapshot_fn=flaky_snapshot, backup_dir=tmp_path / "backups", interval_s=0.05
    )
    await scheduler.start()
    await asyncio.sleep(0.18)
    await scheduler.stop()

    assert attempts["n"] >= 2  # survived the first failure and kept going


def test_version_marker_roundtrip(tmp_path):
    snapshot = tmp_path / "memory.snapshot"
    snapshot.write_text("data")
    write_version_marker(snapshot, version=1)
    assert check_version_marker(snapshot, expected=1) == 1


def test_missing_marker_treated_as_version_1(tmp_path):
    snapshot = tmp_path / "memory.snapshot"
    snapshot.write_text("data")
    assert check_version_marker(snapshot, expected=1) == 1


def test_future_version_raises_mismatch(tmp_path):
    snapshot = tmp_path / "memory.snapshot"
    snapshot.write_text("data")
    write_version_marker(snapshot, version=99)
    with pytest.raises(SchemaVersionMismatchError):
        check_version_marker(snapshot, expected=1)
