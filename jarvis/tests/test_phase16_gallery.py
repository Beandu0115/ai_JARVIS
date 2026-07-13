"""
Phase 16 (Master Prompt §21): Image gallery/editor.

`Done when`: generated images are persisted with the same corruption-safe
pattern as everything else in this codebase (atomic write + backup), not
just held in memory until the process exits. These tests exercise that
directly - by reloading a fresh `Gallery` instance pointed at the same
directory and asserting the image survives - plus the crop edit path
(real Pillow, not a stub) and the deliberate non-build of background
removal (raises, never silently returns the original unedited).
"""
from __future__ import annotations

import base64
from pathlib import Path

import pytest

from jarvis.vision.gallery import (
    Gallery,
    GalleryCorruptedError,
    GalleryImageNotFoundError,
    ImageEditingUnavailableError,
)
from jarvis.vision.lcm.base import GeneratedImage
from jarvis.vision.router.lcm_router import LCMRouter

# A real, tiny 1x1 PNG (same fixture used by test_phase9_lcm.py) so Pillow
# can actually open/crop it - never a fake byte string standing in for an image.
_REAL_PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="


class _FakeLCMProvider:
    name = "fake-lcm"
    tier = "local"

    def __init__(self, image_bytes: bytes | None = None):
        self._image_bytes = image_bytes or base64.b64decode(_REAL_PNG_B64)

    async def generate(self, prompt: str, **kwargs) -> GeneratedImage:
        return GeneratedImage(image_bytes=self._image_bytes, provider_name=self.name, tier=self.tier)


def _make_router() -> LCMRouter:
    router = LCMRouter()
    router.register(_FakeLCMProvider(), is_default=True)
    return router


@pytest.mark.asyncio
async def test_generate_and_save_persists_bytes_and_manifest_entry(tmp_path: Path):
    gallery = Gallery(storage_dir=tmp_path)
    record = await gallery.generate_and_save(_make_router(), "a red bicycle")

    assert record.prompt == "a red bicycle"
    saved_bytes = gallery.get_image_bytes(record.id)
    assert saved_bytes == base64.b64decode(_REAL_PNG_B64)

    listed = gallery.list_images()
    assert [img.id for img in listed] == [record.id]


@pytest.mark.asyncio
async def test_image_survives_process_restart_not_just_in_memory(tmp_path: Path):
    """The literal Definition of Done: not just held in memory until the
    process exits. A fresh `Gallery` object pointed at the same directory
    must see the same image."""
    gallery = Gallery(storage_dir=tmp_path)
    record = await gallery.generate_and_save(_make_router(), "a mountain at dawn")

    reloaded = Gallery(storage_dir=tmp_path)
    listed = reloaded.list_images()
    assert len(listed) == 1
    assert listed[0].id == record.id
    assert reloaded.get_image_bytes(record.id) == base64.b64decode(_REAL_PNG_B64)


@pytest.mark.asyncio
async def test_snapshot_rotates_previous_manifest_into_backup(tmp_path: Path):
    gallery = Gallery(storage_dir=tmp_path)
    await gallery.generate_and_save(_make_router(), "first")
    await gallery.generate_and_save(_make_router(), "second")

    assert (tmp_path / "manifest.json").exists()
    assert (tmp_path / "manifest.json.bak").exists()


@pytest.mark.asyncio
async def test_corrupted_manifest_falls_back_to_backup(tmp_path: Path):
    gallery = Gallery(storage_dir=tmp_path)
    record = await gallery.generate_and_save(_make_router(), "keeper")
    await gallery.generate_and_save(_make_router(), "second-to-corrupt-primary")

    # Corrupt only the primary; the rotated backup (from before the second
    # write) should still be usable for recovery.
    (tmp_path / "manifest.json").write_text("{not valid json", encoding="utf-8")

    recovered = Gallery(storage_dir=tmp_path)
    ids = {img.id for img in recovered.list_images()}
    assert record.id in ids


def test_both_manifests_corrupted_raises_typed_error(tmp_path: Path):
    (tmp_path / "manifest.json").write_text("{not valid", encoding="utf-8")
    (tmp_path / "manifest.json.bak").write_text("{also not valid", encoding="utf-8")
    with pytest.raises(GalleryCorruptedError):
        Gallery(storage_dir=tmp_path)


@pytest.mark.asyncio
async def test_get_bytes_for_unknown_id_raises_typed_error(tmp_path: Path):
    gallery = Gallery(storage_dir=tmp_path)
    with pytest.raises(GalleryImageNotFoundError):
        gallery.get_image_bytes("never-generated")


@pytest.mark.asyncio
async def test_delete_removes_file_and_manifest_entry(tmp_path: Path):
    gallery = Gallery(storage_dir=tmp_path)
    record = await gallery.generate_and_save(_make_router(), "to be deleted")
    gallery.delete_image(record.id)

    assert gallery.list_images() == []
    with pytest.raises(GalleryImageNotFoundError):
        gallery.get_image_bytes(record.id)


@pytest.mark.asyncio
async def test_delete_unknown_id_raises_typed_error_not_silent_noop(tmp_path: Path):
    gallery = Gallery(storage_dir=tmp_path)
    with pytest.raises(GalleryImageNotFoundError):
        gallery.delete_image("never-existed")


# ---------------------------------------------------------------------------
# Editing: crop is real (Pillow); background-removal is a documented deferral
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_crop_produces_a_new_forked_image_not_an_in_place_mutation(tmp_path: Path):
    from PIL import Image
    import io

    # A real 4x4 image so a nontrivial crop box is meaningful.
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color=(255, 0, 0)).save(buf, format="PNG")
    real_image_bytes = buf.getvalue()

    gallery = Gallery(storage_dir=tmp_path)
    router = LCMRouter()
    router.register(_FakeLCMProvider(image_bytes=real_image_bytes), is_default=True)
    original = await gallery.generate_and_save(router, "a red square")

    cropped = gallery.crop(original.id, (0, 0, 2, 2))

    assert cropped.id != original.id
    assert "(cropped)" in cropped.prompt
    # Original is untouched (never mutated in place).
    assert gallery.get_image_bytes(original.id) == real_image_bytes
    with Image.open(io.BytesIO(gallery.get_image_bytes(cropped.id))) as img:
        assert img.size == (2, 2)
    # Both entries independently survive a reload.
    reloaded = Gallery(storage_dir=tmp_path)
    assert {img.id for img in reloaded.list_images()} == {original.id, cropped.id}


@pytest.mark.asyncio
async def test_crop_unknown_id_raises_typed_error(tmp_path: Path):
    gallery = Gallery(storage_dir=tmp_path)
    with pytest.raises(GalleryImageNotFoundError):
        gallery.crop("never-existed", (0, 0, 1, 1))


@pytest.mark.asyncio
async def test_background_removal_raises_rather_than_faking_it(tmp_path: Path):
    """§21/§0.9: no real local/cloud bg-removal provider is wired into
    this build, so this must raise - never silently hand back the
    original image as if it had been processed."""
    gallery = Gallery(storage_dir=tmp_path)
    record = await gallery.generate_and_save(_make_router(), "needs bg removal")
    with pytest.raises(ImageEditingUnavailableError):
        gallery.remove_background(record.id)
