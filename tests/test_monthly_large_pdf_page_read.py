"""Synthetic PDF source-page reads retain byte and ownership checks."""

import hashlib
import os
import shutil

import pymupdf as fitz
import pytest

from app import monthly_report_parallel_pages as parallel, monthly_report_sources as sources
from app.monthly_report_model import synthetic_profiles


@pytest.fixture
def profile(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    return synthetic_profiles()[0]


def synthetic_pdf():
    with fitz.open() as pdf:
        for number in range(3):
            page = pdf.new_page(width=612, height=792)
            page.insert_text((40, 50), f"Synthetic inspection page {number + 1}")
            if number == 1:
                page.set_rotation(90)
        return pdf.tobytes()


def test_file_backed_pages_match_original_and_hash_once_per_batch(profile, monkeypatch):
    content, _ = sources.ingest(profile, "synthetic.pdf", synthetic_pdf())
    with sources._page_read_scope():
        baseline = [sources.page_image(profile, content, n, preview=True) for n in (1, 2, 3)]
    prepared = sources._path(profile, content.source.sha256, ".pdf").parent / "prepared" / content.source.sha256
    shutil.rmtree(prepared)
    monkeypatch.setattr(sources, "MAX_PAGE_READ_CACHE_BYTES", 1)
    real_source_bytes = sources.source_bytes
    def guarded(profile, source, _digests=None):
        if source != content.source:
            return real_source_bytes(profile, source, _digests=_digests)
        pytest.fail("whole PDF was read into memory")
    monkeypatch.setattr(sources, "source_bytes", guarded)
    calls = []
    original = sources._stream_verified_original

    def checked(*args):
        calls.append(args[1].sha256)
        return original(*args)

    monkeypatch.setattr(sources, "_stream_verified_original", checked)
    with sources._page_read_scope():
        actual = [sources.page_image(profile, content, n, preview=True) for n in (1, 2, 3)]
    assert actual == baseline
    assert actual[0].width < actual[0].height
    assert actual[1].width > actual[1].height
    assert len(calls) == 2  # Before the first page and at publication.

    calls.clear()
    with sources._page_read_scope():
        cached = [sources.page_image(profile, content, n, preview=True) for n in (1, 2, 3)]
    assert cached == baseline
    assert len(calls) == 1


def test_large_source_changed_during_raster_never_publishes_derivative(profile, monkeypatch):
    content, _ = sources.ingest(profile, "synthetic.pdf", synthetic_pdf())
    monkeypatch.setattr(sources, "MAX_PAGE_READ_CACHE_BYTES", 1)
    path = sources._path(profile, content.source.sha256, ".pdf")
    original_raster = sources.print_page_image

    def change_during_read(*args, **kwargs):
        result = original_raster(*args, **kwargs)
        path.unlink()
        path.write_bytes(b"synthetic replacement")
        return result

    monkeypatch.setattr(sources, "print_page_image", change_during_read)
    with pytest.raises(ValueError, match="integrity check"):
        sources.page_image(profile, content, 1)
    cache = path.parent / "prepared" / content.source.sha256 / f"1-{sources.PRINT_CACHE_PURPOSE}.json"
    assert not cache.exists()


def test_cached_standalone_pdf_preview_rejects_replaced_original(profile):
    content, _ = sources.ingest(profile, "synthetic.pdf", synthetic_pdf())
    sources.page_image(profile, content, 1, preview=True)
    path = sources._path(profile, content.source.sha256, ".pdf")
    path.unlink()
    path.write_bytes(b"synthetic replacement")
    with pytest.raises(ValueError, match="integrity check"):
        sources.page_image(profile, content, 1, preview=True)


def test_file_backed_page_cannot_open_another_sites_source(profile, monkeypatch):
    content, _ = sources.ingest(profile, "synthetic.pdf", synthetic_pdf())
    monkeypatch.setattr(sources, "MAX_PAGE_READ_CACHE_BYTES", 1)
    with pytest.raises((OSError, ValueError)):
        sources.page_image(synthetic_profiles()[1], content, 1, preview=True)


def test_file_backed_worker_rejects_replacement_and_stricter_limit(tmp_path, monkeypatch):
    raw = synthetic_pdf()
    path = tmp_path / "worker.pdf"
    path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(parallel, "_WORKER_PDF", None)
    monkeypatch.setattr(parallel, "_WORKER_KEY", None)
    job = (str(path), digest, 1, 96, 20_000_000, len(raw))
    try:
        number, image = parallel._raster_page(job)
        assert number == 1 and image.width > 0
        with pytest.raises(ValueError, match="integrity check"):
            parallel._raster_page((*job[:-1], len(raw) - 1))
        replacement = tmp_path / "replacement.pdf"
        replacement.write_bytes(raw + b"changed")
        os.replace(replacement, path)
        with pytest.raises(ValueError, match="integrity check"):
            parallel._raster_page(job)
    finally:
        if parallel._WORKER_PDF is not None:
            parallel._WORKER_PDF.close()
