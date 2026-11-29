"""Round 18: a failed source retry must not restart accepted work."""
from dataclasses import replace
from io import BytesIO

from docx import Document
import pymupdf as fitz
import pytest

from app import monthly_report_sources as sources
from app.monthly_report_mbcx_pdf import prepare_whole_pdf
from app.monthly_report_model import synthetic_profiles
from app.monthly_report_setup import merge_blocks


@pytest.fixture
def profile(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    return synthetic_profiles()[0]


def test_scoped_docx_retry_preserves_reviewed_siblings_and_skips_duplicate(
        profile, monkeypatch):
    service = b"Synthetic fan inspection completed. No replacement approved."
    chemical = b"Synthetic water check: chlorides 340 ppm. Correction pending."
    first, messages = sources.ingest_batch(profile, (
        ("service.txt", service),
        ("retry.docx", b"not an OOXML package"),
        ("chemical.txt", chemical),
    ))
    assert [item.source.filename for item in first] == ["service.txt", "chemical.txt"]
    assert any("Not read: retry.docx" in message for message in messages)
    reviewed = tuple(
        replace(item, source=replace(
            item.source, service_date="2026-09-12",
            facility=profile.facilities[0].key,
            classification=kind, captions=((1, caption),)))
        for item, kind, caption in zip(
            first, ("Vendor service", "Water treatment"),
            ("Reviewed service evidence", "Reviewed chemical evidence"))
    )

    word = Document()
    word.add_paragraph("Synthetic valve inspection completed on September 12, 2026.")
    stream = BytesIO()
    word.save(stream)
    corrected = stream.getvalue()

    original_ingest = sources.ingest
    calls = []

    def track_ingest(profile_arg, filename, raw, **kwargs):
        calls.append(filename)
        return original_ingest(profile_arg, filename, raw, **kwargs)

    monkeypatch.setattr(sources, "ingest", track_ingest)
    retried, retry_messages = sources.ingest_batch(
        profile, (("retry.docx", corrected), ("service.txt", service)), reviewed)
    assert calls == ["retry.docx"], "Accepted originals must not be parsed on retry"
    assert retried[:2] == reviewed
    assert [item.source.filename for item in retried] == [
        "service.txt", "chemical.txt", "retry.docx"]
    assert len({item.source.sha256 for item in retried}) == 3
    assert any("Duplicate skipped: service.txt" in message for message in retry_messages)
    assert not any("Not read:" in message for message in retry_messages)
    for item, raw in zip(retried, (service, chemical, corrected)):
        assert sources.source_bytes(profile, item.source) == raw

    repeated, messages = sources.ingest_batch(
        profile, (("retry.docx", corrected),), retried)
    assert repeated == retried
    assert calls == ["retry.docx"]
    assert any("Duplicate skipped: retry.docx" in message for message in messages)


def _pdf(label, count):
    with fitz.open() as doc:
        for number in range(1, count + 1):
            page = doc.new_page(width=792 if number == 2 else 612,
                                height=612 if number == 2 else 792)
            page.insert_text((50, 50),
                             f"Synthetic {label} commissioning inspection page {number} completed.")
        return doc.tobytes()


def test_complete_mbcx_retry_after_last_page_failure_keeps_existing_work(
        profile, monkeypatch):
    prior_raw, retry_raw = _pdf("prior", 1), _pdf("new", 3)
    prior, _ = sources.ingest(profile, "prior.pdf", prior_raw)
    incoming, _ = sources.ingest(profile, "incoming.pdf", retry_raw)
    prior, additions = prepare_whole_pdf(profile, prior, {})
    existing = replace(additions["mbcx_report"], text="Independent manual page note.")
    blocks = {"mbcx_report": existing}
    original = sources.page_image

    def fail_last(profile_arg, item, number, **kwargs):
        if item.source.id == incoming.source.id and number == 3:
            raise ValueError("Synthetic final-page interruption")
        return original(profile_arg, item, number, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sources, "page_image", fail_last)
        with pytest.raises(ValueError, match="Synthetic final-page interruption"):
            prepare_whole_pdf(profile, incoming, blocks)
    assert blocks == {"mbcx_report": existing}
    assert not incoming.source.client_page_reviews
    assert sources.source_bytes(profile, prior.source) == prior_raw
    assert sources.source_bytes(profile, incoming.source) == retry_raw

    revised, additions = prepare_whole_pdf(profile, incoming, blocks)
    added = additions["mbcx_report"]
    expected = tuple(sources.source_reference(revised.source, n) for n in (1, 2, 3))
    assert added.references == expected
    assert len(added.asset_hashes) == 3
    merged = merge_blocks(existing, added)
    assert merged.text == existing.text
    assert merged.references == existing.references + expected
    assert merged.asset_hashes == existing.asset_hashes + added.asset_hashes
    assert merged.asset_captions == existing.asset_captions + added.asset_captions
    assert revised.source.selected_pages == (1, 2, 3)
    assert prepare_whole_pdf(profile, revised, {"mbcx_report": merged}) == (revised, {})
    assert sources.source_bytes(profile, prior.source) == prior_raw
    assert sources.source_bytes(profile, revised.source) == retry_raw
