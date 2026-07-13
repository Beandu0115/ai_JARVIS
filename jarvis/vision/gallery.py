"""
Image gallery/editor (Master Prompt §21, Phase 16).

A thin UI/service layer over the already-built `LCMRouter` (Phase 9,
§13) - generate, view, organize, and (per §21's own conditional
language, "if a real local or cloud provider... exists at build time")
do basic edits on images already produced through JARVIS.

**Crop is real** (Pillow, a genuine local image-processing library,
imported and exercised here - not a stub). **Background removal is
deliberately not built in this pass**: no real local model or cloud API
for it is wired into this codebase today, and per §0.9/§21's own
governing rule, faking one (e.g. a naive color-key "removal" that would
mangle most real photos) would be exactly the kind of untestable,
looks-like-it-works capability §0.1 warns against. It is a documented
deferral, not a silent gap - the same treatment already given to Browser
MCP (until Phase 7) and Calendar MCP (until Phase 14).

Persistence follows the same corruption-safe pattern as
`SkillsRegistry`/`LocalVectorStore`: a JSON manifest, atomic
write-then-rename, with the previous manifest rotated into a `.bak`
before every write - generated images are not just held in memory until
the process exits (§21's Definition of Done).
"""
from __future__ import annotations

import io
import json
import logging
import shutil
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from jarvis.vision.lcm.base import GeneratedImage
from jarvis.vision.router.lcm_router import LCMRouter

logger = logging.getLogger("jarvis.vision.gallery")


class GalleryError(Exception):
    """Base for gallery-layer failures."""


class GalleryImageNotFoundError(GalleryError):
    """Raised for an unknown image id - deleting/reading/cropping
    something that was never saved (or already deleted) is a caller bug
    worth surfacing, not a silent no-op (§0.2)."""


class GalleryCorruptedError(GalleryError):
    """Both the primary and backup manifest are unusable."""


class ImageEditingUnavailableError(GalleryError):
    """Raised by an edit operation with no real backing implementation
    (e.g. background-removal, deliberately deferred - see module
    docstring). Never silently returns the original image unedited."""


@dataclass
class GalleryImage:
    id: str
    prompt: str
    provider_name: str
    tier: str
    mime_type: str
    created_at: float
    degraded: bool = False


class Gallery:
    def __init__(self, storage_dir: str | Path):
        self._storage_dir = Path(storage_dir)
        self._images_dir = self._storage_dir / "images"
        self._manifest_path = self._storage_dir / "manifest.json"
        self._images: dict[str, GalleryImage] = {}
        self._images_dir.mkdir(parents=True, exist_ok=True)
        if self._manifest_path.exists():
            self._load_manifest()

    # -- generation --------------------------------------------------------

    async def generate_and_save(
        self, router: LCMRouter, prompt: str, provider: str | None = None, **kwargs: Any
    ) -> GalleryImage:
        """Generates via the LCM router then persists the result
        immediately (image bytes + manifest entry) - a crash right after
        generation loses nothing, since there is no in-memory-only window
        where the image exists but hasn't been written to disk."""
        generated: GeneratedImage = await router.generate(prompt, provider=provider, **kwargs)
        image_id = uuid.uuid4().hex
        record = GalleryImage(
            id=image_id,
            prompt=prompt,
            provider_name=generated.provider_name,
            tier=generated.tier,
            mime_type=generated.mime_type,
            created_at=time.time(),
            degraded=generated.degraded,
        )
        self._write_image_bytes(image_id, generated.image_bytes)
        self._images[image_id] = record
        self._snapshot()
        logger.info("gallery image saved id=%s provider=%s degraded=%s", image_id, generated.provider_name, generated.degraded)
        return record

    # -- read path -----------------------------------------------------------

    def list_images(self) -> list[GalleryImage]:
        return sorted(self._images.values(), key=lambda img: img.created_at, reverse=True)

    def get_image_bytes(self, image_id: str) -> bytes:
        if image_id not in self._images:
            raise GalleryImageNotFoundError(image_id)
        path = self._image_path(image_id)
        if not path.exists():
            raise GalleryImageNotFoundError(f"{image_id} is in the manifest but its file is missing on disk")
        return path.read_bytes()

    def delete_image(self, image_id: str) -> None:
        if image_id not in self._images:
            raise GalleryImageNotFoundError(image_id)
        path = self._image_path(image_id)
        if path.exists():
            path.unlink()
        del self._images[image_id]
        self._snapshot()
        logger.info("gallery image deleted id=%s", image_id)

    # -- editing ---------------------------------------------------------

    def crop(self, image_id: str, box: tuple[int, int, int, int]) -> GalleryImage:
        """Real crop via Pillow. Saves the cropped result as a *new*
        gallery entry (never overwrites the original in place - the same
        "never mutate, always fork" discipline `SkillsRegistry.refine()`
        already applies to versioned content)."""
        from PIL import Image  # local import: keeps this an optional editing path

        original_bytes = self.get_image_bytes(image_id)
        original_record = self._images[image_id]
        try:
            with Image.open(io.BytesIO(original_bytes)) as img:
                cropped = img.crop(box)
                buffer = io.BytesIO()
                fmt = (img.format or "PNG")
                cropped.save(buffer, format=fmt)
        except Exception as exc:
            raise GalleryError(f"crop failed for image '{image_id}': {exc}") from exc

        new_id = uuid.uuid4().hex
        new_record = GalleryImage(
            id=new_id,
            prompt=f"{original_record.prompt} (cropped)",
            provider_name=original_record.provider_name,
            tier=original_record.tier,
            mime_type=original_record.mime_type,
            created_at=time.time(),
            degraded=original_record.degraded,
        )
        self._write_image_bytes(new_id, buffer.getvalue())
        self._images[new_id] = new_record
        self._snapshot()
        logger.info("gallery image cropped source=%s new=%s box=%s", image_id, new_id, box)
        return new_record

    def remove_background(self, image_id: str) -> GalleryImage:
        """Deliberately not built in this pass - see module docstring.
        Raises rather than faking a low-quality removal (§0.1/§0.2)."""
        raise ImageEditingUnavailableError(
            "background removal has no real local/cloud provider wired into this build "
            "(§21: deferred until one exists, not faked)"
        )

    # -- persistence: atomic write + rotating backup, mirrors
    # SkillsRegistry.snapshot/load exactly (§20.3) -------------------------

    def _image_path(self, image_id: str) -> Path:
        return self._images_dir / f"{image_id}.bin"

    def _write_image_bytes(self, image_id: str, data: bytes) -> None:
        path = self._image_path(image_id)
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        tmp_path.write_bytes(data)
        tmp_path.replace(path)

    def _snapshot(self) -> None:
        if self._manifest_path.exists():
            shutil.copy2(self._manifest_path, self._manifest_path.with_suffix(".json.bak"))

        payload = {"images": [asdict(img) for img in self._images.values()]}
        tmp_path = self._manifest_path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(payload), encoding="utf-8")
        tmp_path.replace(self._manifest_path)

    def _load_manifest(self) -> None:
        try:
            self._load_manifest_from(self._manifest_path)
            return
        except (FileNotFoundError, GalleryCorruptedError) as primary_exc:
            backup_path = self._manifest_path.with_suffix(".json.bak")
            logger.warning(
                "gallery primary manifest unusable path=%s error=%s - trying backup %s",
                self._manifest_path, primary_exc, backup_path,
            )
            try:
                self._load_manifest_from(backup_path)
                logger.info("gallery manifest recovered from backup path=%s", backup_path)
            except (FileNotFoundError, GalleryCorruptedError) as backup_exc:
                raise GalleryCorruptedError(
                    f"both primary ({self._manifest_path}) and backup ({backup_path}) "
                    f"gallery manifests are unusable: primary={primary_exc}, backup={backup_exc}"
                ) from backup_exc

    def _load_manifest_from(self, path: Path) -> None:
        if not path.exists():
            raise FileNotFoundError(str(path))
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            for item in raw["images"]:
                record = GalleryImage(**item)
                self._images[record.id] = record
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise GalleryCorruptedError(f"malformed gallery manifest at {path}: {exc}") from exc
