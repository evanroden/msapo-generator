"""Run the existing Monthly latency workload with reproducible synthetic bytes.

Use ONLY in isolated containers, never in a live Streamlit process. Restores
none of the process-wide patches because this CLI intentionally exits after
one synthetic benchmark phase. It does not use production storage or clients.
"""
from __future__ import annotations

import argparse
from io import BytesIO
from itertools import count
from pathlib import Path
import random
import re
import sys
from zipfile import ZipFile, ZipInfo

from PIL import Image
from docx.document import Document as DocumentClass

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


_FIXED_ID = "[<0123456789ABCDEF0123456789ABCDEF><FEDCBA9876543210FEDCBA9876543210>]"


def deterministic_noise(size, sigma, *, ordinal):
    """Seeded Pillow L image with bounded synthetic texture variance."""
    width, height = size
    seed = (width * 1000003 + height * 1009 + int(sigma * 100) * 13 + ordinal)
    img = Image.frombytes("L", size, random.Random(seed).randbytes(width * height))
    return img.point(lambda value: max(0, min(255, round(128 + (value - 128) * sigma / 74))))


def canonical_docx(raw):
    """Normalize only ZIP metadata; leave every source part's bytes unchanged."""
    result = BytesIO()
    with ZipFile(BytesIO(raw)) as original, ZipFile(result, "w") as target:
        for member in original.infolist():
            info = ZipInfo(member.filename, (2000, 1, 1, 0, 0, 0))
            info.compress_type = member.compress_type
            info.external_attr = member.external_attr
            info.create_system = member.create_system
            target.writestr(info, original.read(member.filename))
    return result.getvalue()


def _id_array(value):
    """Accept exactly two PDF strings of 16 bytes, in either legal encoding."""
    if not value.startswith('[') or not value.endswith(']'):
        return False
    position, end = 1, len(value) - 1
    for _ in range(2):
        while position < end and value[position].isspace():
            position += 1
        if position >= end:
            return False
        if value[position] == '<':
            close = value.find('>', position + 1, end)
            if close < 0 or not re.fullmatch(r'[0-9A-Fa-f]{32}', value[position + 1:close]):
                return False
            position = close + 1
            continue
        if value[position] != '(':
            return False
        position += 1
        depth, length = 1, 0
        while position < end and depth:
            character = value[position]
            position += 1
            if character == '\\':
                if position >= end:
                    return False
                escaped = value[position]
                position += 1
                if escaped in '\r\n':
                    if escaped == '\r' and position < end and value[position] == '\n':
                        position += 1
                    continue
                if escaped in '01234567':
                    for _ in range(2):
                        if position < end and value[position] in '01234567':
                            position += 1
                        else:
                            break
                length += 1
            elif character == '(':
                depth += 1
                length += 1
            elif character == ')':
                depth -= 1
                length += depth > 0
            else:
                if ord(character) > 255:
                    return False
                length += 1
        if depth or length != 16:
            return False
    return not value[position:end].strip()


def _valid_pdf_id(document):
    """Ask the PDF parser for the decoded ID, including literal strings."""
    if not document.is_pdf or document.is_repaired or document.needs_pass:
        return False
    kind, value = document.xref_get_key(-1, "ID")
    return kind == "array" and _id_array(value)


def stable_pdf_bytes(build, *, attempts=20):
    """Return a valid synthetic PDF with the expected two 16-byte IDs.

    The first ID can persist across repeated saves, including when its PDF
    representation is a literal string. Validate the parsed ID instead of
    hoping that another save happens to emit two hexadecimal strings.
    """
    import pymupdf
    for _ in range(attempts):
        raw = build()
        try:
            with pymupdf.open(stream=raw, filetype="pdf") as document:
                if _valid_pdf_id(document):
                    return raw
        except (ValueError, RuntimeError):
            pass
    raise ValueError("Synthetic PDF must contain exactly one trailer ID pair")


def canonical_pdf(raw):
    """Canonicalize a synthetic PDF ID and let MuPDF rebuild valid offsets."""
    import pymupdf
    try:
        with pymupdf.open(stream=raw, filetype="pdf") as document:
            if not _valid_pdf_id(document):
                raise ValueError("Synthetic PDF must contain exactly one trailer ID pair")
            document.xref_set_key(-1, "ID", _FIXED_ID)
            # Prevent the serializer from immediately creating another random ID.
            return document.tobytes(no_new_id=True)
    except RuntimeError as exc:
        raise ValueError("Synthetic PDF must contain exactly one trailer ID pair") from exc


def install_synthetic_patches():
    """Patch only a disposable benchmark process, not the served application."""
    next_image = count(0)
    Image.effect_noise = lambda size, sigma: deterministic_noise(size, sigma, ordinal=next(next_image))
    original_save = DocumentClass.save

    def stable_save(self, target):
        buffer = BytesIO()
        original_save(self, buffer)
        raw = canonical_docx(buffer.getvalue())
        if hasattr(target, "write"):
            target.write(raw)
        else:
            Path(target).write_bytes(raw)

    DocumentClass.save = stable_save
    from scripts import qa_monthly_preview_latency_e2e as qa
    original_pdf = qa._pdf
    qa._pdf = lambda *args, **kwargs: canonical_pdf(
        stable_pdf_bytes(lambda: original_pdf(*args, **kwargs)))
    return qa


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--part", required=True, choices=("sources", "native"))
    args = parser.parse_args(argv)
    qa = install_synthetic_patches()
    sys.argv = [sys.argv[0], "--part", args.part]
    qa.main()


if __name__ == "__main__":
    main()
