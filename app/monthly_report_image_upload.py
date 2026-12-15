"""Ordinary report photos: raised upload cap, quiet shrink to the storage cap.

Cover photos, logos, line art and transparent marks keep their own stricter
admission rules in monthly_report_cover_images.
"""
from __future__ import annotations

from io import BytesIO

from app.image_open import open_image
from app.monthly_report_cover_images import MAX_COVER_PHOTO_BYTES, image_byte_limit, read_picture_upload
from app.monthly_report_size_limits import limit_bytes

# Largest ordinary photo a person may upload. It is shrunk to print size or
# re-encoded to fit the storage cap (MAX_REPORT_IMAGE_BYTES) before it is kept.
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


def keep_original(raw: bytes, *, used: bytes | None = None,
                  contract: str | None = None, key: str | None = None) -> str | None:
    """Keep an oversized original, content-addressed, with an index line. Returns its name.

    When the using project is already known (contract + key), the binding is
    recorded at write time; otherwise link_original records it later (#1418).
    """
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
            if contract and key:
                entry["projects"] = [_project_binding(contract, key, used=used)]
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


def _valid_original_name(name) -> bool:
    return isinstance(name, str) and "/" not in name and name.endswith(".orig") and name != ".orig"


def _project_binding(contract: str, key: str, *, used: bytes | None = None,
                     asset_reference: str | None = None) -> dict:
    """One project/asset linkage line for an originals index entry (#1418)."""
    import hashlib, time
    binding = {"contract": contract, "key": key, "linked_at": int(time.time())}
    if used is not None:
        binding["derivative"] = hashlib.sha256(used).hexdigest()
    if asset_reference:
        binding["asset"] = asset_reference
    return binding


def _read_original_entry(name) -> dict | None:
    """The index entry for a kept original, or None when absent, foreign or damaged."""
    import json
    if not _valid_original_name(name):
        return None
    try:
        from app.monthly_report_library import _root
        entry = json.loads((_root() / "originals" / "index" / (name + ".json")).read_bytes())
    except Exception:
        return None
    if not isinstance(entry, dict) or entry.get("original") != name:
        return None
    return entry


def link_original(name, *, contract: str, key: str, used: bytes | None = None,
                  asset_reference: str | None = None) -> bool:
    """Bind a kept original to the project that used it (#1418).

    The binding is what later authorizes rehydration: only a project the
    original was actually used in can read it back. Idempotent per
    project + derivative + asset.
    """
    import json
    entry = _read_original_entry(name)
    if entry is None or not contract or not key:
        return False
    binding = _project_binding(contract, key, used=used, asset_reference=asset_reference)
    projects = [b for b in entry.get("projects", ()) if isinstance(b, dict)]
    for existing in projects:
        if (existing.get("contract") == binding["contract"]
                and existing.get("key") == binding["key"]
                and existing.get("derivative") == binding.get("derivative")
                and existing.get("asset") == binding.get("asset")):
            return True
    projects.append(binding)
    entry["projects"] = projects
    try:
        from app.monthly_report_library import _atomic_write, _root
        _atomic_write(_root() / "originals" / "index" / (name + ".json"),
                      json.dumps(entry, sort_keys=True).encode())
    except Exception:
        return False
    return True


def rehydrate_original(name, *, contract: str, key: str,
                       used: bytes | None = None) -> bytes | None:
    """Read a kept original back for a project it was used in (#1418).

    Refuses foreign hashes (no genuine index entry), cross-project reads
    (no binding for this contract + key) and derivative mismatches when the
    normalized copy is supplied. This is the only project-facing read path;
    no arbitrary root/hash lookup is exposed.
    """
    import hashlib
    entry = _read_original_entry(name)
    if entry is None or not contract or not key:
        return None
    derivative = hashlib.sha256(used).hexdigest() if used is not None else None
    authorized = any(
        isinstance(b, dict)
        and b.get("contract") == contract and b.get("key") == key
        and (derivative is None or b.get("derivative") == derivative)
        for b in entry.get("projects", ()))
    if not authorized:
        return None
    return load_original(name)


def bind_photo_original(outcome, *, contract: str | None, key: str | None) -> None:
    """Bind a kept photo original to the project that used it (#1418).

    No-op unless the upload was compressed (so an original was kept) and the
    project is known. The binding is what later authorizes project-scoped
    rehydration; without it the kept original is unreadable by any project.
    """
    if outcome.original_name and contract and key:
        link_original(outcome.original_name, contract=contract, key=key, used=outcome.data)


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


def _unshrinkable_message(upload, size: int, limit: int) -> str:
    """Plain refusal naming the file, its size and the cap actually in force (#1418)."""
    label = getattr(upload, "name", "") or "This image"
    cap = limit // (1024 * 1024)
    return (f"{label} is {size / (1024 * 1024):.1f} MB, over the {cap} MB storage cap, "
            "and could not be reduced safely. "
            "Export a smaller copy; your current artwork is unchanged.")


def read_photo_upload_detailed(upload) -> PhotoUploadOutcome:
    """read_photo_upload with the compression outcome for display (#1243)."""
    limit = image_byte_limit()
    size = getattr(upload, "size", 0)
    if size > limit:
        if size > MAX_REPORT_IMAGE_UPLOAD_BYTES or not hasattr(upload, "getvalue"):
            return PhotoUploadOutcome(read_picture_upload(upload), None, size, size)
        original = bytes(upload.getvalue())
        shrunk = shrink_image(original, limit)
        name = keep_original(original, used=shrunk) if shrunk is not None else None
        if shrunk is None or name is None:
            raise ValueError(_unshrinkable_message(upload, len(original), limit))
        return PhotoUploadOutcome(shrunk, name, len(original), len(shrunk))
    data = read_picture_upload(upload)
    return PhotoUploadOutcome(data, None, len(data), len(data))


def read_photo_upload(upload) -> bytes:
    """Read an ordinary (non-cover) photo upload, shrinking it when over the storage cap.

    An oversized original is kept in the originals store before the shrunk copy is used.
    """
    return read_photo_upload_detailed(upload).data
