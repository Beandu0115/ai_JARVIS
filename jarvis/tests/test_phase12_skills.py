"""
Phase 12 (Master Prompt §21) - `SkillsRegistry` tests.

Covers: exact + semantic matching restricted to active heads, outcome
stat tracking, `refine()` always forking a new version and never
mutating the old one's content, `SkillVersionConflictError` when
refining a non-head version, full lineage via `history()`, and
corruption-safe persistence.
"""
from __future__ import annotations

import pytest

from jarvis.memory.exceptions import (
    SkillNotFoundError,
    SkillsRegistryCorruptedError,
    SkillVersionConflictError,
)
from jarvis.memory.skills import SkillsRegistry
from jarvis.rag.embeddings import HashingEmbedder


def _registry() -> SkillsRegistry:
    return SkillsRegistry(embedder=HashingEmbedder())


def test_register_and_match_by_exact_name():
    registry = _registry()
    registry.register(
        "transcribe_video",
        "Convert a video file to audio and transcribe it with Whisper.",
        steps=["extract audio", "run whisper", "save transcript"],
    )
    matches = registry.match("transcribe_video")
    assert matches
    assert matches[0][0].name == "transcribe_video"
    assert matches[0][1] == 1.0  # exact name match is always rank 1, score 1.0


def test_match_semantic_fallback():
    registry = _registry()
    registry.register(
        "summarize_pdf",
        "Read a PDF document and produce a short written summary.",
        steps=["extract text", "chunk", "summarize"],
    )
    matches = registry.match("how do I get a summary of a document")
    assert matches
    assert matches[0][0].name == "summarize_pdf"


def test_record_outcome_updates_stats_without_bumping_version():
    registry = _registry()
    skill = registry.register("noop", "does nothing", steps=["noop"])
    registry.record_outcome(skill.id, success=True)
    registry.record_outcome(skill.id, success=True)
    registry.record_outcome(skill.id, success=False)

    updated = registry.get(skill.id)
    assert updated.success_count == 2
    assert updated.failure_count == 1
    assert updated.version == 1  # bookkeeping only - never a content version bump


def test_record_outcome_unknown_id_raises():
    registry = _registry()
    with pytest.raises(SkillNotFoundError):
        registry.record_outcome("nope", success=True)


def test_refine_creates_new_version_and_supersedes_old_without_mutating_it():
    registry = _registry()
    v1 = registry.register("flaky_skill", "an early attempt", steps=["do the naive thing"])
    v2 = registry.refine(v1.id, steps=["do the better thing"], reason="v1 kept failing")

    old = registry.get(v1.id)
    new = registry.get(v2.id)

    assert old.status == "superseded"
    assert old.superseded_by == new.id
    assert old.steps == ["do the naive thing"]  # never mutated in place

    assert new.status == "active"
    assert new.version == 2
    assert new.predecessor_id == old.id
    assert new.steps == ["do the better thing"]
    assert new.family_id == old.family_id


def test_match_only_returns_active_heads_not_superseded_versions():
    registry = _registry()
    v1 = registry.register("evolve_me", "first draft description", steps=["a"])
    registry.refine(v1.id, steps=["b"], reason="improved")

    matches = registry.match("evolve_me")
    ids = [v.id for v, _ in matches]
    assert v1.id not in ids  # superseded version must never be matched again


def test_refine_on_already_superseded_version_raises_conflict():
    registry = _registry()
    v1 = registry.register("dual_refine", "desc", steps=["a"])
    registry.refine(v1.id, steps=["b"], reason="first refine")

    with pytest.raises(SkillVersionConflictError):
        registry.refine(v1.id, steps=["c"], reason="second refine off a stale version")


def test_refine_unknown_id_raises_not_found():
    registry = _registry()
    with pytest.raises(SkillNotFoundError):
        registry.refine("nope", steps=["x"], reason="doesn't matter")


def test_history_returns_full_lineage_oldest_first():
    registry = _registry()
    v1 = registry.register("lineage_skill", "desc", steps=["a"])
    v2 = registry.refine(v1.id, steps=["b"], reason="r1")
    v3 = registry.refine(v2.id, steps=["c"], reason="r2")

    lineage = registry.history(v1.family_id)
    assert [v.version for v in lineage] == [1, 2, 3]
    assert [v.id for v in lineage] == [v1.id, v2.id, v3.id]


def test_snapshot_and_load_roundtrip_preserves_lineage(tmp_path):
    path = tmp_path / "skills.json"
    registry = _registry()
    v1 = registry.register("persisted_skill", "desc", steps=["a"])
    registry.refine(v1.id, steps=["b"], reason="improved")
    registry.snapshot(path)

    reloaded = SkillsRegistry.load(path, embedder=HashingEmbedder())
    assert reloaded.active_count() == 1
    assert len(reloaded) == 2
    lineage = reloaded.history(v1.family_id)
    assert [v.version for v in lineage] == [1, 2]
    assert lineage[0].status == "superseded"
    assert lineage[1].status == "active"


def test_load_recovers_from_backup_when_primary_corrupted(tmp_path):
    path = tmp_path / "skills.json"
    registry = _registry()
    registry.register("recoverable", "desc", steps=["a"])
    registry.snapshot(path)
    registry.register("second", "desc2", steps=["b"])
    registry.snapshot(path)  # rotates first snapshot into skills.json.bak

    path.write_text("{not valid json", encoding="utf-8")

    reloaded = SkillsRegistry.load(path, embedder=HashingEmbedder())
    assert reloaded.active_count() == 1
    assert reloaded.match("recoverable")


def test_load_raises_typed_error_when_both_copies_corrupted(tmp_path):
    path = tmp_path / "skills.json"
    path.write_text("{bad", encoding="utf-8")
    backup = path.with_suffix(path.suffix + ".bak")
    backup.write_text("{also bad", encoding="utf-8")

    with pytest.raises(SkillsRegistryCorruptedError):
        SkillsRegistry.load(path, embedder=HashingEmbedder())
