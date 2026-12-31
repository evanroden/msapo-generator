"""Newly reviewed Water pages retain packet order without moving saved pages."""

from dataclasses import asdict, replace
from io import BytesIO
from shutil import which

import pymupdf as fitz
import pytest
from docx import Document

from app import monthly_report_library as library, monthly_report_sources as sources
from app import monthly_report_qa_fixture as fixture
from app.monthly_report_asset_instances import new_asset_instance, source_page_identity, with_asset_instances
from app.monthly_report_asset_review import approve_all_assets, pending_asset_indexes
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_docx import generate_report
from app.monthly_report_model import AssetInstance, ResolvedBlock
from app.monthly_report_section_uploads import prepare_section_pages
from app.monthly_report_source_scope import correct_scope
from app.monthly_report_setup import merge_blocks
from app.monthly_report_testing import isolated
from test_monthly_report_sources import pdf_bytes


# These tests find each attached page in the output by its automatic label.
pytestmark = pytest.mark.usefixtures("print_source_page_labels")


def _block(pages, key="water_reports"):
    references = tuple(f"{source}:{number}:synthetic" for source, number in pages)
    assets = tuple(f"image-{source}-{number}.png" for source, number in pages)
    captions = tuple(f"{source} page {number}" for source, number in pages)
    block = ResolvedBlock(key, "This month", asset_hashes=assets,
                          asset_captions=captions, references=references)
    instances = tuple(new_asset_instance(asset, (ref,), source_caption=caption)
                      for asset, ref, caption in zip(assets, references, captions))
    return approve_all_assets(with_asset_instances(block, instances))


def _pages(block):
    return tuple(source_page_identity(item) for item in block.asset_instances)


def test_late_pages_join_original_packet_before_separate_certificate():
    original = _block((("packet", 1), ("packet", 3), ("certificate", 1)))
    addition = _block((("packet", 2), ("packet", 4)))
    merged = merge_blocks(original, addition)
    assert _pages(merged) == (("packet", 1), ("packet", 2), ("packet", 3),
                              ("packet", 4), ("certificate", 1))
    assert merged.asset_captions == tuple(f"{source} page {number}" for source, number in _pages(merged))
    assert not pending_asset_indexes(merged)
    assert merge_blocks(merged, addition) == merged


@pytest.mark.parametrize("existing,incoming,expected", [
    # A deliberate custom order is not silently sorted.
    ((("packet", 3), ("packet", 1), ("certificate", 1)), (("packet", 2),),
     (("packet", 3), ("packet", 1), ("certificate", 1), ("packet", 2))),
    # A deliberately ordered incoming batch is not silently sorted either.
    ((("packet", 1), ("certificate", 1)), (("packet", 4), ("packet", 2)),
     (("packet", 1), ("certificate", 1), ("packet", 4), ("packet", 2))),
    # A separate source without a packet anchor keeps its selected position.
    ((("packet", 1),), (("certificate", 1), ("certificate", 2)),
     (("packet", 1), ("certificate", 1), ("certificate", 2))),
])
def test_existing_and_incoming_explicit_order_remains(existing, incoming, expected):
    assert _pages(merge_blocks(_block(existing), _block(incoming))) == expected


def test_other_report_sections_remain_append_only():
    existing = _block((("packet", 1), ("certificate", 1)), key="vendor_reports")
    addition = _block((("packet", 2),), key="vendor_reports")
    assert _pages(merge_blocks(existing, addition)) == (("packet", 1), ("certificate", 1), ("packet", 2))


@pytest.mark.parametrize("legacy_saved_order", [False, True])
def test_manual_order_survives_exclusion_reopen_and_reinclusion(monkeypatch, tmp_path, legacy_saved_order):
    from app.monthly_report_page_controls import revise_included_page
    from test_monthly_report_page_manager import _prepared

    profile, content, block = _prepared(monkeypatch, tmp_path, pages=3)
    source = content.source
    moved, source = revise_included_page(block, source, 1, "later")
    wanted = tuple((source.id, n) for n in (2, 1, 3))
    assert _pages(moved) == wanted
    assert moved.manual_page_order == wanted
    if legacy_saved_order:
        # Before this receipt existed, a saved descending packet was the only
        # evidence of its arrangement. Capture it before the page disappears.
        moved = replace(moved, manual_page_order=())
    removed, omitted_source = revise_included_page(moved, source, 1, "omit")
    assert _pages(removed) == (wanted[0], wanted[2])  # Ascending alone is misleading.
    assert removed.manual_page_order == wanted
    reopened = library.block_from_dict(asdict(removed))
    assert reopened.manual_page_order == wanted
    reviewed = replace(omitted_source, selected_pages=source.selected_pages,
                       client_page_reviews=source.client_page_reviews,
                       client_page_exclusions=())
    candidate = replace(content, source=reviewed)
    addition = prepare_section_pages(profile, (candidate,), "water_reports", {reopened.key: reopened},
                                     only_pages=frozenset({(source.id, 1)}))["water_reports"]
    restored = merge_blocks(reopened, addition)
    assert _pages(restored) == wanted
    assert restored.asset_captions == tuple(moved.asset_captions)
    assert not pending_asset_indexes(restored)
    assert merge_blocks(restored, addition) == restored


def test_manual_order_receipt_cannot_override_current_conflicting_order():
    current = _block((("packet", 3), ("packet", 1)))
    current = replace(current, manual_page_order=(("packet", 1), ("packet", 2), ("packet", 3)))
    restored = merge_blocks(current, _block((("packet", 2),)))
    assert _pages(restored) == (("packet", 3), ("packet", 1), ("packet", 2))


@pytest.mark.parametrize("bad", [True, (("packet", True),), (("packet", 0),),
                                  (("packet:other", 1),), (("packet", 1), ("packet", 1))])
def test_invalid_saved_manual_order_is_rejected(bad):
    record = asdict(_block((("packet", 1),)))
    record["manual_page_order"] = bad
    with pytest.raises(library.LibraryError):
        library.block_from_dict(record)


def test_inserting_a_page_keeps_legacy_occurrence_matching_stable():
    base = _block((("packet", 1), ("certificate", 1)))
    old = replace(base, asset_hashes=(*base.asset_hashes, "legacy.png"),
                  asset_captions=(*base.asset_captions, "Saved legacy page"))
    old = with_asset_instances(old, (*base.asset_instances, AssetInstance("legacy:old", "legacy.png")))
    new = _block((("packet", 2),))
    new = replace(new, asset_hashes=(*new.asset_hashes, "legacy.png"),
                  asset_captions=(*new.asset_captions, "Saved legacy page"))
    new = with_asset_instances(new, (*new.asset_instances, AssetInstance("legacy:new", "legacy.png")))
    merged = merge_blocks(old, new)
    assert merged.asset_hashes.count("legacy.png") == 1
    assert _pages(merged) == (("packet", 1), ("packet", 2), ("certificate", 1), None)


def test_replacement_with_changed_bytes_does_not_inherit_old_page_review():
    old = _block((("packet", 1), ("certificate", 1)))
    changed = _block((("packet", 1),))
    changed = replace(changed, asset_hashes=("changed.png",), client_asset_reviews=(),
                      client_reviewed_fingerprint="")
    changed = with_asset_instances(changed, (replace(changed.asset_instances[0], asset="changed.png"),))
    merged = merge_blocks(old, changed)
    assert _pages(merged) == (("packet", 1), ("certificate", 1))
    assert pending_asset_indexes(merged) == (0,)


def _reviewed(content):
    source = content.source
    return replace(content, source=replace(source, client_page_reviews=tuple(
        (n, page_fingerprint(source, n)) for n in source.selected_pages)))


@pytest.mark.skipif(which("libreoffice") is None, reason="real PDF renderer unavailable")
def test_late_reviewed_page_order_survives_reopen_word_and_pdf(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    with isolated("1" * 32):
        draft = fixture.prepare("prefill")
        profile = fixture.profile()
        packet, _ = sources.ingest(profile, "packet.pdf", pdf_bytes(4))
        with fitz.open() as pdf:
            page = pdf.new_page()
            page.insert_text((50, 50), "Synthetic water certificate: sample result within range.")
            certificate_bytes = pdf.tobytes()
        certificate, _ = sources.ingest(profile, "certificate.pdf", certificate_bytes)
        packet, certificate = (
            _reviewed(replace(content, source=correct_scope(
                content.source, profile, (profile.facilities[0].key,))))
            for content in (packet, certificate)
        )

        def add(content, selected, existing=None):
            prior = {} if existing is None else {"water_reports": existing}
            pages = frozenset((content.source.id, n) for n in selected)
            addition = prepare_section_pages(profile, (content,), "water_reports", prior,
                                             only_pages=pages)["water_reports"]
            return merge_blocks(existing, addition)

        block = add(packet, (1, 2, 3))
        block = add(certificate, (1,), block)
        block = add(packet, (4,), block)
        expected = tuple((packet.source.id, n) for n in (1, 2, 3, 4)) + ((certificate.source.id, 1),)
        assert _pages(block) == expected
        assert not pending_asset_indexes(block)
        final = replace(draft, blocks=tuple(b for b in draft.blocks if b.key != "water_reports") + (block,),
                        sources=draft.sources + (packet.source, certificate.source))
        reopened = library.draft_from_dict(library.shared_draft_dict(final))
        reopened_block = next(b for b in reopened.blocks if b.key == "water_reports")
        assert _pages(reopened_block) == expected
        package = generate_report(reopened, acknowledged_fingerprint=reopened.fingerprint,
            asset_loader=lambda ref: library.read_asset(profile.contract, profile.key, ref))
        assert package.docx and package.pdf, package.pdf_error
        captions = tuple(f"packet.pdf · page/item {n}" for n in (1, 2, 3, 4)) + (
            "certificate.pdf · page/item 1",)
        word = "\n".join(p.text for p in Document(BytesIO(package.docx)).paragraphs)
        with fitz.open(stream=package.pdf, filetype="pdf") as pdf:
            pdf_text = "\n".join(page.get_text() for page in pdf)
        for output in (word, pdf_text):
            offsets = [output.find(caption) for caption in captions]
            assert all(offset >= 0 for offset in offsets)
            assert offsets == sorted(offsets)


SITE, OTHER_SITE = "Demonstration North Facility", "Demonstration South Facility"
SIGNED = "Signed by: Synthetic Reviewer"


def _water_pdf(*pages, site=SITE, photo_on=0):
    """A dated Water file. Each page lists its own lines; one may hold a photo."""
    with fitz.open() as pdf:
        for number, lines in enumerate(pages, 1):
            page = pdf.new_page()
            for i, text in enumerate(("Water Treatment", f"Facility: {site}", "Service date: 2026-11-12", *lines)):
                page.insert_text((45, 60 + 17 * i), text, fontsize=11)
            if number == photo_on:
                with fitz.open() as picture:
                    canvas = picture.new_page(width=80, height=80)
                    canvas.draw_rect(canvas.rect, fill=(0.2, 0.4, 0.6))
                    page.insert_image(fitz.Rect(45, 300, 245, 500), stream=canvas.get_pixmap().tobytes("png"))
        return pdf.tobytes()


def _printed_pictures(raw):
    """Digest of every inline picture in printed order."""
    from hashlib import sha256
    document = Document(BytesIO(raw))
    blips = document.element.body.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}blip")
    embed = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
    return [sha256(document.part.related_parts[blip.get(embed)].blob).hexdigest() for blip in blips]


@pytest.mark.skipif(which("libreoffice") is None, reason="real PDF renderer unavailable")
def test_packet_ending_in_a_signed_result_prints_before_its_certificate(tmp_path, monkeypatch):
    from hashlib import sha256
    from app.monthly_report_content_policy import page_requires_deliberate_include
    from app.monthly_report_model import ReportDraft, ReportPeriod, default_sections, synthetic_profiles
    from app.monthly_report_page_controls import revise_included_page
    from app.monthly_report_preview import section_preview_docx

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile, period = synthetic_profiles()[0], ReportPeriod(2026, 11)

    def upload(name, raw):
        content, _ = sources.ingest(profile, name, raw)
        assert content.source.classification == "Water treatment"
        return content

    def approve(content):
        source = content.source
        marks = tuple((n, page_fingerprint(source, n)) for n in source.selected_pages)
        return replace(content, source=replace(source, client_page_reviews=marks, client_page_include_overrides=tuple(
            mark for mark in marks if page_requires_deliberate_include(source, mark[0]))))

    def include(content, existing):
        prior = {} if existing is None else {"water_reports": existing}
        return merge_blocks(existing, prepare_section_pages(
            profile, (content,), "water_reports", prior, period=period,
            only_pages={(content.source.id, n) for n in content.source.selected_pages})["water_reports"])

    # The certificate arrives first and also sorts first by name.
    certificate = upload("a-certificate.pdf", _water_pdf(("Certificate of analysis: chloride 175 mg/L",)))
    packet = upload("packet.pdf", _water_pdf(
        ("Conductivity: 900 uS/cm",), ("Chlorides: 175 mg/L",), ("Free chlorine: 0.8 mg/L",),
        ("Legionella result: Not detected", SIGNED), (SIGNED,), photo_on=4))
    # The signed result is offered; the page holding only a signature is not.
    assert packet.source.selected_pages == (1, 2, 3, 4)
    foreign = approve(upload("other-site.pdf", _water_pdf(("Conductivity: 950 uS/cm",), site=OTHER_SITE)))
    with pytest.raises(ValueError, match="wrong-site"):
        include(foreign, None)

    certificate, packet = approve(certificate), approve(packet)
    block = include(packet, include(certificate, None))
    # The reviewer moves the certificate to the end of the package.
    for _ in packet.source.selected_pages:
        block, moved = revise_included_page(block, certificate.source, 1, "later")
    results = tuple((packet.source.id, n) for n in (1, 2, 3, 4))
    assert _pages(block) == (*results, (certificate.source.id, 1))

    def saved(block, *contents):
        draft = ReportDraft(profile, period, "Synthetic Editor",
                            tuple(section for section in default_sections() if section.key == "water"),
                            (block,), sources=tuple(item.source for item in contents), synthetic=True)
        return library.draft_from_dict(library.shared_draft_dict(draft))

    def check(draft, last):
        block, = draft.blocks
        assert _pages(block) == (*results, (last.source.id, 1)) and not pending_asset_indexes(block)
        load = lambda ref: library.read_asset(profile.contract, profile.key, ref)  # noqa: E731
        wanted = [sha256(load(ref)).hexdigest() for ref in block.asset_hashes]
        assert len(set(wanted)) == 5
        package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=load)
        assert package.pdf, package.pdf_error
        assert [digest for digest in _printed_pictures(package.docx) if digest in wanted] == wanted
        captions = [f"packet.pdf · page/item {n}" for n in (1, 2, 3, 4)] + [f"{last.source.filename} · page/item 1"]
        with fitz.open(stream=package.pdf, filetype="pdf") as pdf:
            text = "\n".join(page.get_text() for page in pdf)
        words = ["\n".join(p.text for p in Document(BytesIO(raw)).paragraphs)
                 for raw in (section_preview_docx(draft, "water", asset_loader=load), package.docx)]
        for printed in (*words, text):
            assert [printed.count(caption) for caption in captions] == [1] * 5
            assert sorted(captions, key=printed.index) == captions
            assert "page/item 5" not in printed and "other-site.pdf" not in printed

    check(saved(block, packet, certificate), certificate)

    # A corrected certificate takes the old one's place; accepted results stay.
    corrected = approve(upload("a-corrected-certificate.pdf", _water_pdf(("Certificate of analysis: chloride 170 mg/L",))))
    remaining, _ = revise_included_page(block, moved, 1, "omit")
    assert _pages(remaining) == results and not pending_asset_indexes(remaining)
    check(saved(include(corrected, remaining), packet, corrected), corrected)
