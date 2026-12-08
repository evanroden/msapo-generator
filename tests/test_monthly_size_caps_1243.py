"""#1243 remaining slices: visible compression + Use original, JSON/DOCX
caps raised/configurable with compress-and-use for JSON, preview
downsample instead of refusal, coverage counts compressed files.
"""
import importlib
import os
import subprocess
import sys
from pathlib import Path
import json
import random
from io import BytesIO

import pymupdf as fitz
import pytest
from PIL import Image

from app import monthly_report_library as library
from app.monthly_report_docx import normalize_report_image
from app.monthly_report_image_upload import (
    PhotoUploadOutcome, load_original, read_photo_upload_detailed,
    register_original_asset,
)
from app.monthly_report_preview import downsampled_preview_pdf


class Upload(BytesIO):
    def __init__(self, data, name="photo.jpg"):
        super().__init__(data)
        self.name = name
        self.size = len(data)


def noisy_jpeg(width=2400, height=1800, quality=95, seed=7):
    # Structured photo (gradient + moderate noise): large at high quality,
    # still shrinkable to a few MB like a real camera photo.
    rng = random.Random(seed)
    image = Image.new("RGB", (width, height))
    image.putdata([((x * 255 // width + rng.randrange(24)) % 256,
                    (y * 255 // height + rng.randrange(24)) % 256,
                    ((x + y) * 255 // (width + height) + rng.randrange(24)) % 256)
                   for y in range(height) for x in range(width)])
    out = BytesIO()
    image.save(out, "JPEG", quality=quality)
    return out.getvalue()


@pytest.fixture
def data_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    return tmp_path


def test_photo_outcome_reports_compression_and_keeps_original(data_dir, monkeypatch):
    from app import monthly_report_image_upload as upload_mod
    monkeypatch.setattr(upload_mod, "image_byte_limit", lambda **kw: 2_000_000)
    raw = noisy_jpeg()
    assert len(raw) > 2_000_000
    outcome = read_photo_upload_detailed(Upload(raw))
    assert isinstance(outcome, PhotoUploadOutcome)
    assert outcome.compressed
    assert outcome.original_bytes == len(raw)
    assert outcome.used_bytes == len(outcome.data) < len(raw)
    assert outcome.line.startswith("Compressed from ")
    assert "Original kept." in outcome.line
    assert load_original(outcome.original_name) == raw


def test_photo_outcome_uncompressed_passthrough(data_dir):
    raw = noisy_jpeg(200, 150, quality=80)
    outcome = read_photo_upload_detailed(Upload(raw))
    assert not outcome.compressed
    assert outcome.data == raw
    assert outcome.original_name is None


def test_use_original_keeps_dimensions_and_asset_is_readable(data_dir, monkeypatch):
    from app import monthly_report_image_upload as upload_mod
    monkeypatch.setattr(upload_mod, "image_byte_limit", lambda **kw: 2_000_000)
    monkeypatch.setattr(library, "MAX_ASSET_BYTES", 1_000_000)
    raw = noisy_jpeg()
    outcome = read_photo_upload_detailed(Upload(raw))
    shrunk = normalize_report_image(outcome.data, ".jpg")
    original = normalize_report_image(load_original(outcome.original_name), ".jpg",
                                      use_original=True)
    assert (original.width, original.height) == (2400, 1800)
    assert (shrunk.width, shrunk.height) != (2400, 1800) or len(shrunk.data) < len(original.data)
    assert len(original.data) > 1_000_000
    # Unregistered oversized assets still refuse; the operator-chosen
    # original registers and reads back.
    with pytest.raises(library.LibraryError):
        library.asset_reference(original.data, "jpg")
    reference = register_original_asset(original.data, "jpg", outcome.original_name)
    assert library.asset_reference(original.data, "jpg") == reference
    from app.monthly_report_model import synthetic_profiles
    profile = synthetic_profiles()[0]
    path = library._profile_path(profile.contract, profile.key) / "assets" / reference
    library._atomic_write(path, original.data)
    assert library.read_asset(profile.contract, profile.key, reference) == original.data


def test_json_over_cap_is_stored_compressed_and_round_trips(data_dir, monkeypatch):
    monkeypatch.setattr(library, "MAX_JSON_BYTES", 4096)
    value = {"schema": 1, "payload": "x" * 20000, "items": list(range(500))}
    stored = library._store_json_bytes(value)
    assert len(stored) <= 4096
    assert stored[:2] == b"\x1f\x8b"
    path = data_dir / "manifest.json"
    path.write_bytes(stored)
    loaded, raw = library._read_with_bytes(path)
    assert loaded == value
    assert raw == stored
    # Small values stay plain JSON.
    small = library._store_json_bytes({"schema": 1})
    assert json.loads(small) == {"schema": 1}


def test_json_decompression_is_bounded(data_dir, monkeypatch):
    monkeypatch.setattr(library, "MAX_JSON_BYTES", 1_000_000)
    monkeypatch.setattr(library, "MAX_JSON_DECOMPRESSED_BYTES", 1000)
    import gzip
    bomb = gzip.compress(json.dumps({"schema": 1, "x": "y" * 100000}).encode(), mtime=0)
    path = data_dir / "manifest.json"
    path.write_bytes(bomb)
    with pytest.raises(library.LibraryError):
        library._read_with_bytes(path)


def test_json_and_docx_caps_are_env_configurable(monkeypatch):
    # No module reloads here: importlib.reload replaces LibraryError in the
    # library module dict, which silently breaks pytest.raises(LibraryError)
    # in every test module imported earlier in the same process. The caps
    # are limit_bytes(...) calls, so exercise that helper directly and check
    # the module constants are wired to it.
    from app.monthly_report_size_limits import limit_bytes
    error_before = library.LibraryError
    monkeypatch.setenv("MSAPO_MAX_JSON_MB", "32")
    monkeypatch.setenv("MSAPO_MAX_DOCX_MB", "300")
    monkeypatch.setenv("MSAPO_MAX_DOCX_EXPANDED_MB", "600")
    monkeypatch.setenv("MSAPO_MAX_DOCX_MEMBER_MB", "150")
    assert limit_bytes("MSAPO_MAX_JSON_MB", 16) == 32 * 1024 * 1024
    assert limit_bytes("MSAPO_MAX_DOCX_MB", 256) == 300 * 1024 * 1024
    assert limit_bytes("MSAPO_MAX_DOCX_EXPANDED_MB", 512) == 600 * 1024 * 1024
    assert limit_bytes("MSAPO_MAX_DOCX_MEMBER_MB", 128) == 150 * 1024 * 1024
    monkeypatch.delenv("MSAPO_MAX_JSON_MB")
    monkeypatch.delenv("MSAPO_MAX_DOCX_MB")
    monkeypatch.delenv("MSAPO_MAX_DOCX_EXPANDED_MB")
    monkeypatch.delenv("MSAPO_MAX_DOCX_MEMBER_MB")
    imp = importlib.import_module("app.monthly_report_import")
    assert library.MAX_JSON_BYTES == limit_bytes("MSAPO_MAX_JSON_MB", 16)
    assert imp.MAX_DOCX_BYTES == limit_bytes("MSAPO_MAX_DOCX_MB", 256)
    assert imp.MAX_EXPANDED_BYTES == limit_bytes("MSAPO_MAX_DOCX_EXPANDED_MB", 512)
    assert imp.MAX_MEMBER_BYTES == limit_bytes("MSAPO_MAX_DOCX_MEMBER_MB", 128)
    assert library.LibraryError is error_before


def test_json_and_docx_caps_are_env_configurable_on_fresh_import():
    # Reloading these shared modules in the pytest process replaces exception
    # classes already imported by other tests. Check fresh imports separately.
    environment = dict(os.environ)
    environment.update({
        "MSAPO_MAX_JSON_MB": "32",
        "MSAPO_MAX_DOCX_MB": "300",
        "MSAPO_MAX_DOCX_EXPANDED_MB": "600",
        "MSAPO_MAX_DOCX_MEMBER_MB": "150",
    })
    code = """
from app import monthly_report_import as imp, monthly_report_library as lib
assert lib.MAX_JSON_BYTES == 32 * 1024 * 1024
assert imp.MAX_DOCX_BYTES == 300 * 1024 * 1024
assert imp.MAX_EXPANDED_BYTES == 600 * 1024 * 1024
assert imp.MAX_MEMBER_BYTES == 150 * 1024 * 1024
"""
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
        env=environment, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr



def test_docx_defaults_raised():
    from app.monthly_report_import import MAX_DOCX_BYTES, MAX_EXPANDED_BYTES, MAX_MEMBER_BYTES
    assert MAX_DOCX_BYTES >= 256 * 1024 * 1024
    assert MAX_EXPANDED_BYTES >= 512 * 1024 * 1024
    assert MAX_MEMBER_BYTES >= 128 * 1024 * 1024


def noisy_pdf(pages=6):
    with fitz.open() as pdf:
        for index in range(pages):
            page = pdf.new_page(width=612, height=792)
            image = noisy_jpeg(1200, 900, quality=92, seed=index + 1)
            page.insert_image(page.rect, stream=image)
            page.insert_text((40, 40), f"Page {index + 1}", fontsize=12)
        return pdf.tobytes()


def test_preview_downsamples_instead_of_refusing():
    raw = noisy_pdf()
    budget = 300_000
    assert len(raw) > budget
    with fitz.open(stream=raw, filetype="pdf") as pdf:
        result = downsampled_preview_pdf(pdf, budget)
    assert result is not None
    assert len(result) <= budget
    with fitz.open(stream=result, filetype="pdf") as pdf:
        assert len(pdf) == 6


def test_preview_downsample_returns_none_when_impossible():
    raw = noisy_pdf(2)
    with fitz.open(stream=raw, filetype="pdf") as pdf:
        assert downsampled_preview_pdf(pdf, 500) is None


def test_coverage_counts_compressed_files(data_dir, monkeypatch):
    from app import monthly_report_image_upload as upload_mod
    from app.monthly_report_extraction_coverage import compressed_file_count
    monkeypatch.setattr(upload_mod, "image_byte_limit", lambda **kw: 2_000_000)
    assert compressed_file_count() == 0
    read_photo_upload_detailed(Upload(noisy_jpeg()))
    assert compressed_file_count() == 1
    read_photo_upload_detailed(Upload(noisy_jpeg(seed=11)))
    assert compressed_file_count() == 2
