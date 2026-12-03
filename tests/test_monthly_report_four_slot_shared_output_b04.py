"""Source-bound four-slot recovery through shared history and native Word output."""
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from io import BytesIO

from docx import Document
from docx.oxml.ns import qn
from PIL import Image
import pytest

from app import monthly_report_library as library
from app.monthly_report_asset_review import approve_asset, pending_asset_indexes
from app.monthly_report_docx import assemble_docx
from app.monthly_report_model import ResolvedBlock
from scripts.qa_four_slot_recovery_fixture import SLOTS
from tests.test_monthly_report_four_slot_recovery import combined
from tests.test_monthly_report_four_slot_refusals import stage_all
from tests.test_monthly_report_start_import import save_start


def _pixels(raw):
    with Image.open(BytesIO(raw)) as image:
        rgb = image.convert("RGB")
        return rgb.size, sha256(rgb.tobytes()).hexdigest()


def _drawing_pixels(raw):
    document = Document(BytesIO(raw))
    # Follow each physical drawing's relationship, not merely the media
    # directory: a repeated drawing of one image must count twice.
    return Counter(
        _pixels(document.part.related_parts[blip.get(qn("r:embed"))].blob)
        for blip in document.element.body.xpath(".//a:blip")
    )


def _reviewed_word_outputs(combined):
    app, initial, manual, first, second = combined
    originals = (first.read_bytes(), second.read_bytes())
    old_pixels, expected = map(_drawing_pixels, originals)
    assert sum(expected.values()) == len(expected) == 4
    assert not old_pixels.keys() & expected.keys()

    stage_all(app)
    delivered = save_start(app)
    contract, site_key, period = delivered.profile.contract, delivered.profile.key, delivered.period
    old = library.load_snapshot(contract, site_key, period)
    assert old.revision == 1 and old.draft == initial

    def asset_loader(reference):
        return library.read_asset(contract, site_key, reference)

    for slot in SLOTS:
        block = next(b for b in delivered.blocks if b.key == slot)
        assert len(block.asset_hashes) == 1
        assert pending_asset_indexes(block) == (0,)

    # The picture-only source deliberately has empty Equipment and Training
    # headings. Complete those unrelated required fields as a reviewer would,
    # before testing the public picture gate; do not bypass preflight.
    blocks = {block.key: block for block in delivered.blocks}
    for field_key, text in (
        ("equipment_issues", "TEST ONLY - synthetic equipment inspection completed."),
        ("training_summary", "TEST ONLY - synthetic training session completed."),
    ):
        existing = blocks.get(field_key)
        assert existing is None or not (existing.text.strip() or existing.rows
                                        or existing.extra_tables or existing.asset_hashes
                                        or existing.org_nodes)
        blocks[field_key] = ResolvedBlock(field_key, "This month", text=text)
    delivered = replace(delivered, blocks=tuple(blocks.values()))

    # Replacing an image must not grant the client-output approval.
    with pytest.raises(ValueError, match="new or changed picture"):
        assemble_docx(delivered, asset_loader=asset_loader,
                      acknowledged_fingerprint=delivered.fingerprint)

    reviewed = replace(delivered, blocks=tuple(
        approve_asset(block, 0) if block.key in SLOTS else block
        for block in delivered.blocks
    ))
    published = library.save_snapshot(reviewed, expected_revision=old.revision,
                                      entered_editor="Synthetic Reviewer")
    reopened = library.load_snapshot(contract, site_key, period)
    assert reopened == published and reopened.revision == 2
    assert library.load_snapshot_version(contract, site_key, period, 1) == old

    for draft in (published.draft, reopened.draft):
        for slot in SLOTS:
            block = next(b for b in draft.blocks if b.key == slot)
            assert not pending_asset_indexes(block)
        assert next(b.text for b in draft.blocks if b.key == "activity_summary") == manual
        word = assemble_docx(draft, asset_loader=asset_loader,
                             acknowledged_fingerprint=draft.fingerprint)
        assert _drawing_pixels(word) == expected
        document = Document(BytesIO(word))
        text = "\n".join(p.text for p in document.paragraphs)
        assert text.count(manual) == 1
        assert "TEST ONLY invented source inspection." not in text
    assert (first.read_bytes(), second.read_bytes()) == originals
    return published.draft, reopened.draft, asset_loader


def test_four_slot_reviews_and_shared_history_survive_native_word_reopen(combined):
    _reviewed_word_outputs(combined)


def test_four_slot_shared_reopen_public_pdf_preserves_all_picture_occurrences(
        combined, monkeypatch, tmp_path):
    import pymupdf as fitz
    from app import pdf_converter
    from app.monthly_report_docx import generate_report

    _, _, manual, first, second = combined
    originals = (first.read_bytes(), second.read_bytes())
    old_pixels, expected = map(_drawing_pixels, originals)
    assert len(expected) == sum(expected.values()) == 4
    assert not old_pixels.keys() & expected.keys()
    saved, reopened, asset_loader = _reviewed_word_outputs(combined)
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)

    def inspect(draft):
        package = generate_report(
            draft, asset_loader=asset_loader,
            acknowledged_fingerprint=draft.fingerprint)
        assert package.fingerprint == draft.fingerprint
        assert package.pdf and not package.pdf_error, package.pdf_error
        assert _drawing_pixels(package.docx) == expected
        occurrences = Counter()
        rasters = []
        text = []
        with fitz.open(stream=package.pdf, filetype="pdf") as document:
            assert len(document) > 0
            for page in document:
                text.append(page.get_text())
                raster = page.get_pixmap(alpha=False)
                rasters.append((raster.width, raster.height,
                                sha256(raster.samples).hexdigest()))
                # Inventory drawn instances, not merely page resources.
                for info in page.get_image_info(xrefs=True):
                    assert info["xref"] > 0
                    embedded = document.extract_image(info["xref"])
                    occurrences[_pixels(embedded["image"])] += 1
                    box = fitz.Rect(info["bbox"])
                    assert not box.is_empty
                    assert box.x0 >= page.rect.x0 - 1
                    assert box.y0 >= page.rect.y0 - 1
                    assert box.x1 <= page.rect.x1 + 1
                    assert box.y1 <= page.rect.y1 + 1
        assert occurrences == expected
        assert not occurrences.keys() & old_pixels.keys()
        normalized = " ".join(" ".join(text).split())
        assert normalized.count(manual) == 1
        assert "TEST ONLY invented source inspection." not in normalized
        return rasters

    # Each call uses the ordinary package generation path; the second loads
    # the separately reopened snapshot, not a copied output or saved PDF.
    assert inspect(saved) == inspect(reopened)
    assert (first.read_bytes(), second.read_bytes()) == originals
