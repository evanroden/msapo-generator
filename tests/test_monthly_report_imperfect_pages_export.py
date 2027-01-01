"""Real imperfect PDF pages: explicit review, exclusion, and final report output.

Uses the immutable archived vendor/water evidence (never client documents).
Synthetic headless output checks are NOT authentic owner/browser acceptance.
"""
from dataclasses import replace
from io import BytesIO
from shutil import which
from zipfile import ZipFile

import pymupdf as fitz
import pytest
from docx import Document

from app import monthly_report_library as library
from app import monthly_report_qa_fixture as fixture
from app import monthly_report_sources as sources
from app.monthly_report_content_policy import page_fingerprint, page_allowed
from app.monthly_report_docx import generate_report
from app.monthly_report_qa_imperfect_docs import load_pack
from app.monthly_report_section_uploads import prepare_section_pages
from app.monthly_report_testing import isolated


# These tests find each attached page in the output by its automatic label.
pytestmark = pytest.mark.usefixtures("print_source_page_labels")


def _read_originals():
    with ZipFile(BytesIO(load_pack())) as archive:
        return (
            archive.read("QA_Vendor_Service_MixedPages.pdf"),
            archive.read("QA_Water_Treatment_MixedPages.pdf"),
        )


def _mark_reviewed(content, wanted):
    selected = replace(
        content.source, selected_pages=wanted,
        client_page_reviews=tuple(
            (n, page_fingerprint(content.source, n)) for n in wanted),
    )
    return replace(content, source=selected)


def test_actual_imperfect_pdf_review_filters_and_idempotence(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    with isolated("e" * 32):
        fixture.prepare("prefill")
        profile = fixture.profile()
        vendor_bytes, water_bytes = _read_originals()
        vendor, _ = sources.ingest(profile, "QA_Vendor_Service_MixedPages.pdf", vendor_bytes)
        water, _ = sources.ingest(profile, "QA_Water_Treatment_MixedPages.pdf", water_bytes)

        # Upload alone cannot authorize client-facing page inclusion.
        with pytest.raises(ValueError, match="Check page 1"):
            prepare_section_pages(profile, (vendor,), "improvements", {})
        from app.monthly_report_content_policy import page_status
        for n in (2, 3, 4, 5):
            # Even a forged review receipt cannot authorize blank, legal or
            # signature-only material. A priced page prints with its prices
            # covered (#1780).
            blocked = _mark_reviewed(vendor, (n,))
            assert not page_allowed(blocked.source, n)
            if page_status(vendor.source.page_texts[n - 1])[0] == "pricing":
                covered = prepare_section_pages(profile, (blocked,), "improvements", {})["improvements"]
                assert covered.asset_hashes == (sources.covered_page_asset(profile, blocked.source, n),)
                continue
            with pytest.raises(ValueError, match="Check page"):
                prepare_section_pages(profile, (blocked,), "improvements", {})

        vendor = _mark_reviewed(vendor, (1,))
        water = _mark_reviewed(water, (1, 2))
        assert all(page_allowed(vendor.source, n) for n in (1,))
        assert all(page_allowed(water.source, n) for n in (1, 2))
        activity = prepare_section_pages(profile, (vendor,), "improvements", {})
        chemical = prepare_section_pages(profile, (water,), "water_reports", activity)
        assert len(activity["improvements"].asset_hashes) == 1
        assert len(chemical["water_reports"].asset_hashes) == 2
        assert tuple(activity["improvements"].references) == (
            sources.source_reference(vendor.source, 1),)
        assert tuple(chemical["water_reports"].references) == (
            sources.source_reference(water.source, 1),
            sources.source_reference(water.source, 2))
        assert "service_calls" not in activity
        assert "service_calls" not in chemical
        assert prepare_section_pages(profile, (vendor,), "improvements", activity) == {}
        assert prepare_section_pages(profile, (water,), "water_reports", chemical) == {}
        assert all(library.read_asset(profile.contract, profile.key, ref)
                   for block in (*activity.values(), *chemical.values())
                   for ref in block.asset_hashes)


@pytest.mark.skipif(which("libreoffice") is None, reason="real PDF renderer unavailable")
def test_actual_imperfect_pdf_pages_survive_word_and_pdf_generation(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    with isolated("f" * 32):
        draft = fixture.prepare("prefill")
        profile = fixture.profile()
        vendor_bytes, water_bytes = _read_originals()
        vendor, _ = sources.ingest(profile, "QA_Vendor_Service_MixedPages.pdf", vendor_bytes)
        water, _ = sources.ingest(profile, "QA_Water_Treatment_MixedPages.pdf", water_bytes)
        vendor = _mark_reviewed(vendor, (1,))
        water = _mark_reviewed(water, (1, 2))
        activity = prepare_section_pages(profile, (vendor,), "improvements", {})
        chemistry = prepare_section_pages(profile, (water,), "water_reports", activity)
        existing = tuple(b for b in draft.blocks if b.key not in {"improvements", "water_reports"})
        final = replace(draft, blocks=(*existing, *activity.values(), *chemistry.values()),
                        sources=(*draft.sources, vendor.source, water.source))
        # Match the deployed guided exporter: source pages are resolved from
        # the selected report's verified asset library, not an in-memory mock.
        def asset_loader(reference):
            return library.read_asset(profile.contract, profile.key, reference)

        package = generate_report(
            final,
            acknowledged_fingerprint=final.fingerprint,
            asset_loader=asset_loader,
        )
        assert package.docx and package.pdf, package.pdf_error
        assert package.docx.startswith(b"PK") and package.pdf.startswith(b"%PDF-")
        refs = activity["improvements"].references + chemistry["water_reports"].references
        assert len(refs) == len(set(refs)) == 3

        word = Document(BytesIO(package.docx))
        assert word is not None
        with ZipFile(BytesIO(package.docx)) as archive:
            media = [archive.read(n) for n in archive.namelist()
                     if n.startswith("word/media/") and not n.endswith("/")]
            assert media, "Reviewed technical document pictures did not reach Word output"
            xml = b"\n".join(archive.read(n) for n in archive.namelist()
                             if n.endswith(".xml"))
            assert b"$4,875.00" not in xml
            assert b"GENERAL TERMS AND CONDITIONS" not in xml
        with fitz.open(stream=package.pdf, filetype="pdf") as pdf:
            assert len(pdf) >= 4
            assert sum(bool(p.get_images(full=True)) for p in pdf) >= 3
            text = "\n".join(p.get_text() for p in pdf)
            assert "$4,875.00" not in text
            assert "GENERAL TERMS AND CONDITIONS" not in text


def _mark_reviewed_with_captions(content):
    """Simulate the reviewer's per-page "Include page" click, with the
    caption the served journey used."""
    source = content.source
    captions = dict(source.captions)
    for number in source.selected_pages:
        captions.setdefault(number, f"{source.filename} · page/item {number}")
    source = replace(source, captions=tuple(sorted(captions.items())))
    reviews = dict(source.client_page_reviews)
    for number in source.selected_pages:
        reviews[number] = page_fingerprint(source, number)
    return replace(content, source=replace(
        source, client_page_reviews=tuple(sorted(reviews.items()))))


@pytest.mark.skipif(which("libreoffice") is None, reason="real PDF renderer unavailable")
def test_step6_selected_pages_all_reach_output(tmp_path, monkeypatch):
    """#1169 Step 6: every selected page of the served batch reaches the
    generated Word/PDF as a screenshot. The ambiguous pages (no longer
    misclassified "CMMS export") and the different-site page (unclassified)
    route to Activity, and the reviewed delegated water page is no longer
    excluded from the Activity Add. The image-only scan was never selected,
    so it stays held and contributes no page."""
    from datetime import date as _date

    from app.monthly_report_auto_page_routing import batch_destinations, route_pages
    from app.monthly_report_section_uploads import included_pages, source_destinations
    from app.monthly_report_setup import merge_report_block
    from app.monthly_report_source_details import correct_source_details

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    with isolated("e" * 32):
        draft = fixture.prepare("prefill")
        profile = fixture.profile()
        period = fixture.PERIOD
        with ZipFile(BytesIO(load_pack())) as archive:
            evidence = {name: archive.read(name) for name in archive.namelist()
                        if name.endswith(".pdf")}
        batch = (
            ("QA_Vendor_Service_MixedPages.pdf", evidence["QA_Vendor_Service_MixedPages.pdf"]),
            ("QA_Water_Treatment_MixedPages.pdf", evidence["QA_Water_Treatment_MixedPages.pdf"]),
            ("QA_Water_Treatment_ImageOnlyScan.pdf", evidence["QA_Water_Treatment_ImageOnlyScan.pdf"]),
            ("bad.docx", b"not an OOXML package"),
            ("QA_Vendor_AmbiguousDate.pdf", evidence["QA_Vendor_AmbiguousDate.pdf"]),
            ("QA_Chemical_DifferentSite.pdf", evidence["QA_Chemical_DifferentSite.pdf"]),
            ("QA_Vendor_Service_MixedPages.pdf", evidence["QA_Vendor_Service_MixedPages.pdf"]),
        )
        contents, _ = sources.ingest_batch(profile, batch)
        with fitz.open() as changed_doc:
            changed_doc.new_page().insert_text(
                (72, 72), "Updated synthetic service reading 26.0 PSID.")
            changed_raw = changed_doc.tobytes()
        contents, _ = sources.ingest_batch(
            profile, (("QA_Vendor_Service_MixedPages.pdf", changed_raw),), tuple(contents))
        assert len(contents) == 6

        vendor = next(c for c in contents if c.source.filename == "QA_Vendor_Service_MixedPages.pdf"
                      and "25.1 PSID" in c.source.page_texts[0])
        changed = next(c for c in contents if c.source.filename == "QA_Vendor_Service_MixedPages.pdf"
                       and "26.0 PSID" in c.source.page_texts[0])
        different = next(c for c in contents
                         if c.source.filename == "QA_Chemical_DifferentSite.pdf")
        north = next(f.key for f in profile.facilities if f.title == "Demo North")
        south = next(f.key for f in profile.facilities if f.title == "Demo South")
        vendor_source = correct_source_details(
            vendor.source, profile, _date(2026, 9, 16), north)
        changed_source = correct_source_details(changed.source, profile, None, north)
        # The generation gate requires explicit site scope for included
        # content from an unsited source; the re-run journey records it.
        different_source = correct_source_details(different.source, profile, None, south)
        contents = tuple(
            replace(c, source=vendor_source) if c.source.id == vendor.source.id else
            replace(c, source=changed_source) if c.source.id == changed.source.id else
            replace(c, source=different_source) if c.source.id == different.source.id else c
            for c in contents)
        contents = tuple(_mark_reviewed_with_captions(c) for c in contents)

        blocks0 = {b.key: b for b in draft.blocks}
        owners = source_destinations(contents, {}, blocks0)
        water_present = any(s.key == "water" and s.included for s in draft.sections)
        spo = tuple(i for i, o in owners.items() if water_present and o == {"water_reports"})
        water = next(c for c in contents
                     if c.source.filename == "QA_Water_Treatment_MixedPages.pdf")
        scan = next(c for c in contents
                    if c.source.filename == "QA_Water_Treatment_ImageOnlyScan.pdf")
        # A proposed Water section is not a selection or approval of the
        # image-only scan, whether its classification is known or unresolved.
        assert water.source.id in spo
        assert set(spo) <= {water.source.id, scan.source.id}
        choices = route_pages(contents, profile, period=period, overrides={},
                              owned=included_pages(blocks0))
        assert all(ch.destination is None
                   for ch in choices if ch.source_id == scan.source.id)
        dests = batch_destinations(
            choices, spo, (),
            {c.source.id: frozenset(c.source.selected_pages) for c in contents})
        assert len(dests) == 6
        prepared = sources.prepare_pages(profile, contents, tuple(dests))
        by_key = {b.key: b for b in prepared}
        assert len(by_key["improvements"].asset_hashes) == 5
        assert len(by_key["water_reports"].asset_hashes) == 1

        blocks = dict(blocks0)
        specs = {b.key: b for s in draft.sections for b in s.blocks}
        for b in prepared:
            blocks[b.key] = merge_report_block(
                blocks.get(b.key), b, specs.get(b.key), specs.get(b.key))
        final = replace(draft, blocks=tuple(blocks.values()),
                        sources=tuple(c.source for c in contents))

        def asset_loader(reference):
            return library.read_asset(profile.contract, profile.key, reference)

        package = generate_report(
            final, acknowledged_fingerprint=final.fingerprint, asset_loader=asset_loader)
        assert package.docx and package.pdf, package.pdf_error
        # The changed re-upload shares the vendor filename, so its page-1
        # caption is identical to the original's: it must appear twice.
        expected = {
            "QA_Vendor_Service_MixedPages.pdf · page/item 1": 2,
            "QA_Water_Treatment_MixedPages.pdf · page/item 1": 1,
            "QA_Vendor_AmbiguousDate.pdf · page/item 1": 1,
            "QA_Vendor_AmbiguousDate.pdf · page/item 2": 1,
            "QA_Chemical_DifferentSite.pdf · page/item 1": 1,
        }
        word = Document(BytesIO(package.docx))
        full = "\n".join(p.text for p in word.paragraphs)
        for caption, want in expected.items():
            assert full.count(caption) == want, caption
        with fitz.open(stream=package.pdf, filetype="pdf") as pdf:
            text = "\n".join(p.get_text() for p in pdf)
            for caption, want in expected.items():
                assert text.count(caption) == want, caption
                pages = [i for i, p in enumerate(pdf) if caption in p.get_text()]
                assert len(pages) == want, caption
