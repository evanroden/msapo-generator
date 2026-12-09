"""Ordinary report photos: raised upload cap, quiet shrink to the storage cap.

Cover photos, logos, line art and transparent marks keep their own stricter
admission rules in monthly_report_cover_images.
"""
from __future__ import annotations

from io import BytesIO, SEEK_END
from pathlib import Path

from app.image_open import open_image
from app.monthly_report_cover_images import MAX_COVER_PHOTO_BYTES, image_byte_limit
from app.monthly_report_size_limits import limit_bytes
from app.monthly_report_upload_limits import byte_limit_label


class PhotoUploadError(ValueError):
    """A sanitized, actionable refusal from the photo intake boundary."""


# Largest ordinary photo a person may upload. It is shrunk to print size or
# re-encoded to fit the 30 MiB storage cap before it is kept.
MAX_REPORT_IMAGE_UPLOAD_BYTES = limit_bytes("MSAPO_MAX_REPORT_IMAGE_MB", 100)
_SHRINK_MIN_EDGE = 2000
_MAX_PIXELS = 40_000_000  # keeps decode memory bounded on a 512 MB host


def image_upload_limit(*, cover_photo: bool = False) -> int:
    """Admission size before print normalization; storage stays at image_byte_limit."""
    return MAX_COVER_PHOTO_BYTES if cover_photo else MAX_REPORT_IMAGE_UPLOAD_BYTES


def shrink_image(raw: bytes, limit: int) -> bytes | None:
    """Quietly re-encode an oversized opaque photo as JPEG at or under ``limit``.

    The caller keeps the original elsewhere. Returns None when the image cannot
    be shrunk safely (transparent, unreadable, or still too big at JPEG quality
    85 and a long edge of about 2000 px).
    """
    try:
        from PIL import Image
        with open_image(BytesIO(raw), formats=("JPEG", "PNG", "TIFF", "BMP", "WEBP")) as image:
            if image.format not in ("JPEG", "PNG", "TIFF", "BMP", "WEBP"):
                return None
            if getattr(image, "n_frames", 1) > 1:
                return None  # animated: a static re-encode would drop frames
            if image.width * image.height > _MAX_PIXELS:
                return None
            if image.mode in ("P", "LA", "PA") and "transparency" in image.info:
                return None
            if "A" in image.getbands():
                # An alpha channel that is fully opaque (common in screenshots and
                # exports) carries no transparency, so a JPEG copy loses nothing.
                if image.getchannel("A").getextrema()[0] != 255:
                    return None
            if image.format == "JPEG":
                image.draft("RGB", (max(image.width // 2, _SHRINK_MIN_EDGE), max(image.height // 2, _SHRINK_MIN_EDGE)))
            from PIL import ImageOps
            work = ImageOps.exif_transpose(image).convert("RGB")
        edge = max(work.size)
        while True:
            out = BytesIO()
            work.save(out, "JPEG", quality=85, optimize=True)
            if out.tell() <= limit:
                return out.getvalue()
            edge = int(edge * 0.8)
            if edge < _SHRINK_MIN_EDGE:
                return None
            work.thumbnail((edge, edge))
    except Exception:
        return None


def keep_original(raw: bytes, *, used: bytes | None = None) -> str | None:
    """Keep an oversized original, content-addressed, with an index line. Returns its name."""
    import hashlib, json, time
    try:
        from app.monthly_report_library import _atomic_write, _root
        name = hashlib.sha256(raw).hexdigest() + ".orig"
        target = _root() / "originals" / name
        if not target.exists():
            _atomic_write(target, raw)
            entry = {"original": name, "bytes": len(raw), "saved_at": int(time.time())}
            if used is not None:
                entry["used_bytes"] = len(used)
                entry["compressed_to"] = hashlib.sha256(used).hexdigest()
            index = _root() / "originals" / "index" / (name + ".json")
            _atomic_write(index, json.dumps(entry, sort_keys=True).encode())
        return name
    except Exception:
        return None


def load_original(name: str | None) -> bytes | None:
    """Read a kept original by its content-addressed name."""
    if not name or "/" in name or not name.endswith(".orig"):
        return None
    try:
        from app.monthly_report_library import _root
        target = _root() / "originals" / name
        return target.read_bytes() if target.is_file() else None
    except Exception:
        return None


def _original_index_entries() -> list[dict]:
    import json
    try:
        from app.monthly_report_library import _root
        folder = _root() / "originals" / "index"
        entries = []
        for path in sorted(folder.glob("*.json")):
            try:
                entry = json.loads(path.read_bytes())
            except Exception:
                continue
            if isinstance(entry, dict):
                entries.append(entry)
        return entries
    except Exception:
        return []


def compressed_original_count() -> int:
    """How many kept originals were compressed for report use (#1243)."""
    return sum(1 for entry in _original_index_entries() if entry.get("compressed_to"))


def register_original_asset(raw: bytes, extension: str, original_name: str | None) -> str:
    """Register an operator-chosen original asset above the storage cap.

    Returns the asset reference. The registration is what lets the
    library store and read back an asset larger than MAX_ASSET_BYTES:
    the operator explicitly chose the original over the compressed copy.
    """
    import hashlib, json
    from app.monthly_report_library import _atomic_write, _root
    reference = hashlib.sha256(raw).hexdigest() + "." + extension
    if original_name:
        index = _root() / "originals" / "index" / (original_name + ".json")
        try:
            entry = json.loads(index.read_bytes()) if index.is_file() else {"original": original_name}
        except Exception:
            entry = {"original": original_name}
        assets = list(entry.get("assets", ()))
        if reference not in assets:
            assets.append(reference)
        entry["assets"] = assets
        _atomic_write(index, json.dumps(entry, sort_keys=True).encode())
    return reference


def original_asset_allowed(reference: str) -> bool:
    """True when this asset was registered as an operator-chosen original."""
    return any(reference in entry.get("assets", ())
               for entry in _original_index_entries())


from dataclasses import dataclass


@dataclass(frozen=True)
class PhotoUploadOutcome:
    """What an ordinary photo upload became (compression is silent; #1243)."""

    data: bytes
    original_name: str | None
    original_bytes: int
    used_bytes: int

    @property
    def compressed(self) -> bool:
        return self.original_name is not None and self.used_bytes < self.original_bytes

    @property
    def line(self) -> str:
        def mb(value):
            return f"{value / (1024 * 1024):.1f} MB" if value >= 1024 * 1024 else f"{value / 1024:.0f} KB"
        return (f"Compressed from {mb(self.original_bytes)} to {mb(self.used_bytes)} "
                f"for the report. Original kept.")


def _photo_name(upload) -> str:
    """Name the selected file without exposing a local path or control text."""
    name = Path(str(getattr(upload, "name", "")).replace("\\", "/")).name
    return "".join(char if char.isprintable() else " " for char in name).strip()[:160] or "selected photo"


def _bounded_photo_bytes(upload, filename: str, *, unadvertised_cap: int) -> bytes:
    """Read the actual file under the upload cap, restoring its original cursor."""
    advertised = getattr(upload, "size", None)
    # Before this path supported larger ordinary-photo uploads, a stream
    # without size metadata was admitted only to the ordinary image cap.
    # Keep that existing bound for streams whose metadata is unavailable.
    cap = (MAX_REPORT_IMAGE_UPLOAD_BYTES if type(advertised) is int else
           min(MAX_REPORT_IMAGE_UPLOAD_BYTES, unadvertised_cap))
    too_large = (f"Photo {filename}: the file exceeds the {byte_limit_label(cap)} upload limit. "
                 "Choose a smaller copy; your current artwork is unchanged.")
    if type(advertised) is int and advertised > cap:
        raise PhotoUploadError(too_large)
    try:
        position = upload.tell()
        try:
            upload.seek(0, SEEK_END)
            actual = upload.tell()
        finally:
            upload.seek(position)
    except (AttributeError, OSError, TypeError, ValueError) as exc:
        raise PhotoUploadError(f"Photo {filename}: the file could not be read. "
                         "Choose it again; your current artwork is unchanged.") from exc
    if type(actual) is not int or actual < 0:
        raise PhotoUploadError(f"Photo {filename}: the file size could not be read. "
                         "Choose it again; your current artwork is unchanged.")
    if actual > cap:
        raise PhotoUploadError(too_large)
    if type(advertised) is int and advertised != actual:
        raise PhotoUploadError(f"Photo {filename}: the file size changed while it was being read. "
                         "Choose it again; your current artwork is unchanged.")
    try:
        try:
            upload.seek(0)
            # Only the exact built-in and Streamlit types have the known
            # BytesIO copy-on-write behavior. Unknown streams get a bounded read.
            from streamlit.runtime.uploaded_file_manager import UploadedFile
            raw = (BytesIO.getvalue(upload) if type(upload) in (BytesIO, UploadedFile)
                   else upload.read(cap + 1))
        finally:
            upload.seek(position)
    except (AttributeError, OSError, TypeError, ValueError) as exc:
        raise PhotoUploadError(f"Photo {filename}: the file could not be read. "
                         "Choose it again; your current artwork is unchanged.") from exc
    if not isinstance(raw, bytes) or len(raw) != actual:
        raise PhotoUploadError(f"Photo {filename}: the file changed while it was being read. "
                         "Choose it again; your current artwork is unchanged.")
    if len(raw) > cap:
        raise PhotoUploadError(too_large)
    if not raw:
        raise PhotoUploadError(f"Photo {filename} is empty. Choose another image; your current artwork is unchanged.")
    return raw


def read_photo_upload_detailed(upload, *, allow_lower_cap_shrink: bool = False) -> PhotoUploadOutcome:
    """Read with a compression outcome; only known photos opt into extra shrinking.

    This helper also receives logos and diagrams. A separately configured
    lower library cap must not introduce a new lossy conversion for them.
    """
    from app import monthly_report_library as library
    photo_limit = image_byte_limit()
    limit = min(photo_limit, library.MAX_ASSET_BYTES)
    filename = _photo_name(upload)
    original = _bounded_photo_bytes(upload, filename, unadvertised_cap=photo_limit)
    if len(original) > limit:
        if limit < photo_limit and not allow_lower_cap_shrink:
            # Keep only the exact shrink the old photo cap already required.
            # If that result misses the lower library cap, do not introduce a
            # second or stronger lossy conversion for an unknown image role.
            shrunk = shrink_image(original, photo_limit) if len(original) > photo_limit else None
            if shrunk is None or len(shrunk) > limit:
                raise PhotoUploadError(f"Photo {filename}: the image exceeds the {byte_limit_label(limit)} "
                                       "storage limit. Export a smaller copy; your current artwork is unchanged.")
        else:
            shrunk = shrink_image(original, limit)
        if shrunk is None:
            raise PhotoUploadError(f"Photo {filename}: the image exceeds the {byte_limit_label(limit)} "
                             "storage limit and could not be reduced safely. "
                             "Export a smaller copy; your current artwork is unchanged.")
        name = keep_original(original, used=shrunk)
        if name is None:
            raise PhotoUploadError(f"Photo {filename}: the original could not be retained. "
                             "Retry the upload; your current artwork is unchanged.")
        return PhotoUploadOutcome(shrunk, name, len(original), len(shrunk))
    return PhotoUploadOutcome(original, None, len(original), len(original))


def read_photo_upload(upload) -> bytes:
    """Read an ordinary (non-cover) photo upload, shrinking it when over the storage cap.

    An oversized original is kept in the originals store before the shrunk copy is used.
    """
    return read_photo_upload_detailed(upload).data
