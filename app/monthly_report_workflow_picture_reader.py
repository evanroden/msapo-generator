"""Identify explicitly titled outage diagrams in a same-site Word report.

Only the top strip is read, locally and with bounded work. A label is a
suggestion until the caller checks its source, contract policy and destination.
"""
from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import shutil
import subprocess
from zipfile import BadZipFile, ZipFile

from PIL import Image, UnidentifiedImageError
from app.image_open import open_image


def slot_from_heading(text):
    """Recognize one explicit workflow heading, never a body-text mention."""
    line = next((line.strip() for line in str(text).splitlines() if line.strip()), '')
    match = re.search(r'^workflow\s*([12])\b', line, re.IGNORECASE)
    if match is None or not re.search(r'\b(?:outages?|repairs?)\b', line, re.IGNORECASE):
        return ''
    words = re.sub(r'[^a-z0-9]+', ' ', line.casefold()).strip()
    night = bool(re.search(r'\b(?:non business hours|after hours|outside business hours)\b', words))
    without_night = re.sub(r'\b(?:non business hours|after hours|outside business hours)\b', '', words)
    day = bool(re.search(r'\b(?:business hours|daytime)\b', without_night))
    if day == night:
        return ''
    if match.group(1) == '1' and day:
        return 'business_hours_workflow'
    if match.group(1) == '2' and night:
        return 'after_hours_workflow'
    return ''


def _file_sha(path):
    digest = sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _heading(raw):
    if not shutil.which('tesseract'):
        return ''
    try:
        with open_image(BytesIO(raw), formats=("JPEG", "PNG", "GIF", "WEBP", "BMP", "TIFF", "HEIF")) as picture:
            if (picture.width < 320 or picture.height < 120
                    or picture.width * picture.height > 8_000_000):
                return ''
            picture.load()
            strip = picture.crop((0, 0, picture.width, max(120, picture.height // 5))).convert('RGB')
            strip.thumbnail((1600, 400))
            data = BytesIO()
            strip.save(data, format='PNG')
        result = subprocess.run(['tesseract', 'stdin', 'stdout', '-l', 'eng', '--psm', '6'],
                                input=data.getvalue(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=4, check=False)
        return result.stdout.decode('utf-8', 'replace')[:2000] if result.returncode == 0 else ''
    except (OSError, ValueError, UnidentifiedImageError, subprocess.TimeoutExpired,
            Image.DecompressionBombError):
        return ''


@lru_cache(maxsize=32)
def _scan(path_text, digest, size, mtime_ns, candidates):
    path = Path(path_text)
    try:
        if _file_sha(path) != digest:
            return ()
        found = defaultdict(list)
        with ZipFile(path) as archive:
            for identity, part in candidates:
                info = archive.getinfo(part)
                if info.file_size > 10 * 1024 * 1024:
                    continue
                slot = slot_from_heading(_heading(archive.read(info)))
                if slot:
                    found[slot].append(identity)
        # A duplicated label requires an explicit choice; never pick the first.
        return tuple((ids[0], slot) for slot, ids in found.items() if len(ids) == 1)
    except (OSError, ValueError, BadZipFile, KeyError, RuntimeError):
        return ()


def recognize(path, inspection, *, verify=False):
    """Return unique source item IDs mapped to explicit workflow titles."""
    if path is None:
        return {}
    path = Path(path)
    candidates = tuple((item.id, item.image_part) for item in inspection.items
                       if item.kind == 'image' and item.part == 'word/document.xml'
                       and item.section == 'organization' and not item.image_role
                       and item.suggested_slot in ('', 'org_chart')
                       and item.image_part.startswith('word/media/')
                       and item.image_width >= 320 and item.image_height >= 120)
    if not candidates or len(candidates) > 8 or len({part for _, part in candidates}) != len(candidates):
        return {}
    try:
        stat = path.stat()
        if verify and _file_sha(path) != inspection.sha256:
            return {}
        return dict(_scan(str(path), inspection.sha256, stat.st_size, stat.st_mtime_ns, candidates))
    except OSError:
        return {}
