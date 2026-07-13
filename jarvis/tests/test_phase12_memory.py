"""
Phase 12 (Master Prompt §21) - `MemoryStore` tests.

Covers: hybrid dense+sparse recall (a fact matched only by exact keyword,
not semantics, must still be found - §8.1 applied to memory), TTL expiry,
`forget()` raising on unknown ids, and corruption-safe persistence
(primary -> backup -> typed error), mirroring the already-proven
`LocalVectorStore` test shape from Phase 3 exactly, since `MemoryStore`
delegates to it rather than reinventing persistence.
"""
from __future__ import annotations

import time

import pytest

from jarvis.memory.exceptions import MemoryRecordNotFoundError, MemoryStoreCorruptedError
from jarvis.memory.store import MemoryStore
from jarvis.rag.embeddings import HashingEmbedder


def _store() -> MemoryStore:
    return MemoryStore(embedder=HashingEmbedder())


def test_remember_and_recall_semantic():
    store = _store()
    store.remember("The user's favorite programming language is Rust.", kind="preference")
    store.remember("The office wifi password is on the fridge.", kind="fact")

    results = store.recall("what language does the user like")
    assert results
    assert "Rust" in results[0][0].text


def test_recall_finds_exact_keyword_even_when_semantics_are_weak():
    store = _store()
    # A short, opaque identifier - exactly the case §8.1 says dense-only
    # embeddings fail on.
    store.remember("Ticket ref JV-48213 is blocked on infra.", kind="fact")
    results = store.recall("JV-48213")
    assert any("JV-48213" in rec.text for rec, _ in results)


def test_recall_excludes_expired_records():
    store = _store()
    store.remember("This fact expires almost immediately.", kind="fact", ttl_s=0.01)
    time.sleep(0.05)
    results = store.recall("expires almost immediately")
    assert results == []


def test_recall_kind_filter():
    store = _store()
    store.remember("User prefers dark mode.", kind="preference")
    store.remember("Meeting notes: discussed Q3 roadmap.", kind="episodic")

    prefs_only = store.recall("dark mode", kind="preference")
    assert prefs_only and all(rec.kind == "preference" for rec, _ in prefs_only)

    # No "skill" records were ever remembered - the kind filter must
    # exclude every other kind's matches, not just re-rank them.
    none_of_this_kind = store.recall("dark mode", kind="skill")
    assert none_of_this_kind == []


def test_forget_removes_record_and_it_never_resurfaces():
    store = _store()
    rec = store.remember("Temporary fact to be forgotten.", kind="fact")
    store.forget(rec.id)
    assert store.recall("Temporary fact to be forgotten") == []


def test_forget_unknown_id_raises_typed_error():
    store = _store()
    with pytest.raises(MemoryRecordNotFoundError):
        store.forget("does-not-exist")


def test_snapshot_and_load_roundtrip(tmp_path):
    path = tmp_path / "memory.json"
    store = _store()
    store.remember("Persisted fact one.", kind="fact")
    store.remember("Persisted fact two.", kind="preference", ttl_s=3600)
    store.snapshot(path)

    reloaded = MemoryStore.load(path, embedder=HashingEmbedder())
    assert len(reloaded) == 2
    results = reloaded.recall("Persisted fact one")
    assert results and "one" in results[0][0].text


def test_load_recovers_from_backup_when_primary_corrupted(tmp_path):
    path = tmp_path / "memory.json"
    store = _store()
    store.remember("Recoverable fact.", kind="fact")
    store.snapshot(path)
    store.remember("Second snapshot fact.", kind="fact")
    store.snapshot(path)  # rotates the first snapshot into memory.json.bak

    path.write_text("{not valid json", encoding="utf-8")

    reloaded = MemoryStore.load(path, embedder=HashingEmbedder())
    assert len(reloaded) == 1
    assert reloaded.recall("Recoverable fact")


def test_load_raises_typed_error_when_both_copies_corrupted(tmp_path):
    path = tmp_path / "memory.json"
    path.write_text("{bad", encoding="utf-8")
    backup = path.with_suffix(path.suffix + ".bak")
    backup.write_text("{also bad", encoding="utf-8")

    with pytest.raises(MemoryStoreCorruptedError):
        MemoryStore.load(path, embedder=HashingEmbedder())


def test_load_missing_file_raises_typed_error(tmp_path):
    path = tmp_path / "does_not_exist.json"
    with pytest.raises(MemoryStoreCorruptedError):
        MemoryStore.load(path, embedder=HashingEmbedder())
