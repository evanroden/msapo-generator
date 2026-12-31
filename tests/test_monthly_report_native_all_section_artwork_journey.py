"""#304: the combined synthetic all-section journey with artwork, an
attached PDF and the contents page, through real Word and PDF output.

Builds on the B01 journey (tests/test_monthly_report_native_all_section_journey.py)
and adds what pass 5 found missing end to end: a cover photograph on the
first page, a real three-page MBCx PDF attachment inside its own section,
and contents entries that match where each section starts in the PDF.
Only invented content; no served data.
"""
from copy import deepcopy
from dataclasses import replace
from io import BytesIO

import numpy as np
import pymupdf
import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.shared import Inches
from PIL import Image

from app import monthly_report_library as library
from app import monthly_report_sources as sources
from app.monthly_report_asset_review import asset_fingerprint, refresh_asset_source_context
from app.monthly_report_checks import preflight
from app.monthly_report_contents_review import finished_contents_current
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_docx import generate_report
from app.monthly_report_import import inspect_docx
from app.monthly_report_model import OrgChartNode, ReportPeriod, ReportTable
from app.monthly_report_section_uploads import prepare_section_pages
from app.monthly_report_source_scope import correct_scope
from tests.conftest import requires_libreoffice
from tests.test_monthly_report_native_all_section_journey import (
    HEADINGS, OLD_ACTIVITY, TABLES, TEXT, _block, _body_regions, _edit,
)
from tests.test_monthly_report_start_import import report_file, save_start, start_app


# These tests find each attached page in the output by its automatic label.
pytestmark = pytest.mark.usefixtures("print_source_page_labels")


COVER_RGB = (231, 17, 197)
OLD_COVER_RGB = (16, 160, 48)
# The design's own contents list: numbered body sections, no appendix.
CONTENTS = tuple((n, heading.split(" ", 1)[1]) for n, (_, heading) in enumerate(HEADINGS[:12], 1))
# Each attached page carries its own colour, so its rasterized copy can be
# found in the finished PDF without OCR.
MBCX_PAGES = ((200, 30, 30), (30, 60, 210), (240, 170, 10))


def _page_break_section(document, after):
    """End a Word section after a paragraph; the next section starts a page."""
    paragraph = OxmlElement("w:p")
    properties = OxmlElement("w:pPr")
    properties.append(deepcopy(document.element.body.sectPr))
    paragraph.append(properties)
    after.addnext(paragraph)
    return paragraph


def _source(tmp_path):
    """B01's synthetic Word source plus a cover photograph and a static
    contents page in its own Word section, as the native designs have."""
    path = report_file(tmp_path, activity=(OLD_ACTIVITY,), contact=True)
    source = Document(path)
    for key, heading in HEADINGS[2:]:
        source.add_heading(heading, level=1)
        if key in TABLES:
            _, columns, row, _ = TABLES[key]
            table = source.add_table(rows=2, cols=len(columns))
            for target, values in zip(table.rows, (columns, row)):
                for cell, value in zip(target.cells, values):
                    cell.text = value
    for paragraph in source.paragraphs:
        if paragraph.style.name == "Heading 1":
            paragraph.paragraph_format.page_break_before = True
    month_line = source.paragraphs[1]._p
    photo = BytesIO()
    Image.new("RGB", (1200, 800), OLD_COVER_RGB).save(photo, "PNG")
    source.add_picture(BytesIO(photo.getvalue()), width=Inches(6))
    picture = source.paragraphs[-1]._p
    month_line.addnext(picture)
    last = _page_break_section(source, picture)
    for text in ("Table of Contents", *(f"Section {n}: {title}" for n, title in CONTENTS)):
        line = source.add_paragraph(text)._p
        last.addnext(line)
        last = line
    _page_break_section(source, last)
    source.save(path)
    return path


def _cover_png():
    stream = BytesIO()
    Image.new("RGB", (1200, 800), COVER_RGB).save(stream, "PNG")
    return stream.getvalue()


def _mbcx_pdf():
    with pymupdf.open() as document:
        for n, colour in enumerate(MBCX_PAGES, 1):
            page = document.new_page(width=612, height=792)
            page.insert_text((72, 90), f"Synthetic MBCx inspection page {n}.", fontsize=12)
            page.draw_rect(pymupdf.Rect(72, 140, 540, 600), color=None,
                           fill=tuple(c / 255 for c in colour))
        return document.tobytes()


def _has_colour(page, rgb, minimum=400):
    pix = page.get_pixmap(matrix=pymupdf.Matrix(0.5, 0.5), alpha=False)
    frame = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
    near = np.all(np.abs(frame.astype(np.int16) - np.asarray(rgb, dtype=np.int16)) <= 30, axis=2)
    return int(near.sum()) >= minimum


def _review_pictures(draft, *keys):
    """The operator's ordinary picture review: relevant and price-free."""
    for key in keys:
        block = refresh_asset_source_context(_block(draft, key), draft.sources)
        draft = _edit(draft, key, client_asset_reviews=tuple(
            asset_fingerprint(block, i) for i in range(len(block.asset_hashes))))
    return draft


@requires_libreoffice
def test_all_sections_with_cover_photo_mbcx_attachment_and_contents(monkeypatch, tmp_path):
    path = _source(tmp_path)
    original = path.read_bytes()

    draft = save_start(start_app(monkeypatch, tmp_path, path))
    assert draft.period == ReportPeriod(2026, 9)
    inspection = inspect_docx(path)
    for section_key, (block_key, columns, row, _) in TABLES.items():
        if not any(b.key == block_key and b.extra_tables for b in draft.blocks):
            item = next(i for i in inspection.items if i.kind == "table" and i.section == section_key)
            draft = _edit(draft, block_key, extra_tables=(ReportTable(
                columns, (row,), reference=f"docx:{inspection.sha256}:{item.id}"),))
    heading_keys = {key for key, _ in HEADINGS}
    draft = replace(draft, sections=tuple(
        replace(s, included=True) if s.key in heading_keys else s for s in draft.sections))
    for key, (_, value) in TEXT.items():
        draft = _edit(draft, key, text=OLD_ACTIVITY if key == "activity_summary" else value)
    draft = _edit(draft, "equipment_issues", extra_tables=(ReportTable(
        ("Equipment", "Issue"), (("Synthetic pump", "Bearing vibration reviewed"),)),))
    draft = _edit(draft, "org_chart", org_nodes=(OrgChartNode("lead", "Synthetic Lead", "Lead"),))

    # A real three-page PDF attached to MBCx through the ordinary source path.
    profile = draft.profile
    content, _ = sources.ingest(profile, "synthetic-mbcx.pdf", _mbcx_pdf())
    pages = tuple(range(1, len(MBCX_PAGES) + 1))
    checked = replace(content.source, client_page_reviews=tuple(
        (n, page_fingerprint(content.source, n)) for n in pages))
    checked = correct_scope(checked, profile, (profile.facilities[0].key,))
    content = replace(content, source=checked)
    mbcx = prepare_section_pages(profile, (content,), "mbcx_report", {})["mbcx_report"]
    assert len(mbcx.asset_hashes) == len(MBCX_PAGES)
    assert not any(b.key == "mbcx_report" and b.asset_hashes for b in draft.blocks)
    draft = replace(draft, blocks=(*(b for b in draft.blocks if b.key != "mbcx_report"), mbcx))
    draft = replace(draft, sources=(*draft.sources, checked))

    # The operator replaces the design's cover photograph with this month's.
    imported_cover = _block(draft, "cover_photo").asset_hashes
    cover = _cover_png()
    reference = library.asset_reference(cover, "png")
    assert len(imported_cover) == 1 and imported_cover != (reference,)
    draft = _edit(draft, "cover_photo", source="This month", asset_hashes=(reference,))

    draft = _review_pictures(draft, "cover_photo")
    blocking = [c for c in preflight(draft) if c.blocking]
    assert not blocking, blocking
    identity = (profile.contract, profile.key, draft.period)
    saved = library.save_snapshot(draft, expected_revision=0, assets=((reference, cover),),
                                  entered_editor="Synthetic reviewer")
    assert saved.revision == 1
    assert library.load_snapshot(*identity) == saved
    cleared = library.save_snapshot(_edit(saved.draft, "activity_summary", text=""),
                                    expected_revision=1, entered_editor="Synthetic reviewer")
    assert cleared.revision == 2
    assert library.load_snapshot(*identity) == cleared
    assert _block(cleared.draft, "activity_summary").text == ""
    revised = _edit(cleared.draft, "activity_summary", text=TEXT["activity_summary"][1])
    # Independent negative controls: financial prose and a priced native
    # proposal cell must block generation, not silently replace a good output.
    for rejected in (
        _edit(revised, "activity_summary", text="Synthetic invoice cost $98765.43."),
        _edit(revised, "proposals", rows=(("Synthetic facility", "Synthetic vendor",
                                           "Synthetic quote $98765.43", "Declined"),)),
    ):
        assert any(c.blocking and c.code == "pricing" for c in preflight(rejected))
    assert not [c for c in preflight(revised) if c.blocking]
    third = library.save_snapshot(revised, expected_revision=2, entered_editor="Synthetic reviewer")
    reopened = library.load_snapshot(*identity)
    assert reopened == third and third.revision == 3
    assert library.load_snapshot_version(*identity, 1).draft == saved.draft
    assert library.load_snapshot_version(*identity, 2).draft == cleared.draft
    assert _block(reopened.draft, "cover_photo").asset_hashes == (reference,)
    assert _block(reopened.draft, "mbcx_report").asset_hashes == mbcx.asset_hashes
    assert _block(reopened.draft, "activity_summary").text == TEXT["activity_summary"][1]
    # Export the durable reopened draft, not the editor's in-memory copy.
    package = generate_report(
        reopened.draft, acknowledged_fingerprint=reopened.draft.fingerprint,
        asset_loader=lambda ref: library.read_asset(profile.contract, profile.key, ref))
    assert package.docx and package.pdf, package.pdf_error

    # The design's static contents page is current, so no stale-contents note.
    assert finished_contents_current(package.docx, reopened.draft.sections)
    assert package.contents_notice == ""

    expected = {"organization": "Synthetic Contact"}
    expected.update({section: value for section, value in TEXT.values()})
    expected.update({section: values[-1] for section, values in TABLES.items() if section not in expected})
    with pymupdf.open(stream=package.pdf, filetype="pdf") as pdf:
        pages = [" ".join(page.get_text().split()) for page in pdf]

        # Cover photograph: the replacement on page 1 only, the old one gone.
        assert _has_colour(pdf[0], COVER_RGB)
        assert not any(_has_colour(page, OLD_COVER_RGB) for page in pdf)
        assert not any(_has_colour(pdf[n], COVER_RGB) for n in range(1, len(pdf)))

        # Contents: one page listing every numbered section in order, before
        # any body section, and each entry's section starts on its own later
        # page in that same order.
        listed = [n for n, text in enumerate(pages) if "Table of Contents" in text]
        assert listed == [1], listed
        entries = [f"Section {n}: {title}" for n, title in CONTENTS]
        positions = [pages[1].find(entry) for entry in entries]
        assert all(p >= 0 for p in positions) and positions == sorted(positions), positions
        starts = []
        for _, heading in HEADINGS:
            hits = [n for n, text in enumerate(pages) if heading in text]
            assert len(hits) == 1, (heading, hits)
            starts.append(hits[0])
        assert starts[0] > 1 and starts == sorted(set(starts))
        for entry, (_, heading), start in zip(entries, HEADINGS, starts):
            assert heading.split(" ", 1)[1] in entry and pages[start].startswith(heading), (entry, start)

        # Every section's own content, exactly once and inside its section.
        for i, (section, _) in enumerate(HEADINGS):
            end = starts[i + 1] if i + 1 < len(starts) else len(pages)
            region = "".join(pages[starts[i]:end]).replace(" ", "")
            value = expected[section].replace(" ", "")
            assert value in region, (section, region)
            assert sum(text.replace(" ", "").count(value) for text in pages) == 1, section

        # The attached MBCx PDF: all three pages, in order, inside section 4.
        mbcx_start, mbcx_end = starts[3], starts[4]
        found = []
        for colour in MBCX_PAGES:
            hits = [n for n in range(len(pdf)) if _has_colour(pdf[n], colour)]
            assert len(hits) == 1, (colour, hits)
            found.append(hits[0])
        assert found == sorted(set(found)) and all(mbcx_start <= n < mbcx_end for n in found), (found, starts)
        for n, page in enumerate(found, 1):
            assert f"synthetic-mbcx.pdf · page/item {n}" in pages[page]
        assert all(abs(page.rect.width - 612) < 1 and abs(page.rect.height - 792) < 1 for page in pdf)
        assert all(OLD_ACTIVITY not in text and "98765.43" not in text for text in pages)
        assert "42" in pages[starts[2]] or any("42" in text for text in pages[starts[2]:starts[3]])

    # Word: the contents page precedes the body, and the source is untouched.
    word = Document(BytesIO(package.docx))
    texts = [p.text for p in word.paragraphs]
    assert texts.index("Table of Contents") < texts.index(HEADINGS[0][1])
    regions = _body_regions(word)
    for section, value in expected.items():
        assert regions[section].count(value) == 1, section
        assert all(value not in text for key, text in regions.items() if key != section)
    # Native tables must retain their exact editable cell values; the positive
    # 42-ton engineering control is included, not removed by financial policy.
    for _, (_, columns, row, _) in TABLES.items():
        assert any(tuple(cell.text for cell in table.rows[0].cells) == columns
                   and any(tuple(cell.text for cell in r.cells) == row for r in table.rows[1:])
                   for table in word.tables), row
    assert OLD_ACTIVITY not in " ".join(regions.values())
    assert "98765.43" not in " ".join(regions.values())
    assert library.imported_original(profile.contract, profile.key).read_bytes() == original
    assert path.read_bytes() == original
