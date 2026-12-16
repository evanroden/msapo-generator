"""#1174: picture-converted contacts get standard native table geometry.

Owner decision (2026-12-11): contacts converted from a picture-only source
receive a standard table layout automatically so native Word/PDF generation
works. The geometry guard stays for non-contact blocks and for contact
tables whose columns are not the known contact schema.
"""
from dataclasses import replace
from io import BytesIO

import pytest
from docx import Document
from docx.oxml.ns import qn

from app.monthly_report_contact_capability import can_create_contact_fields
from app.monthly_report_model import ReportTable
from scripts.qa_four_slot_recovery_fixture import build_sources
from tests.test_monthly_report_four_slot_recovery import route
from tests.test_monthly_report_start_import import start_app, save_start

CONTACT_COLUMNS = ("Facility", "Role", "Name", "Phone", "Email")
ROW = ("Demo North", "Engineer", "Invented Contact", "202-555-0100", "invented@example.invalid")


@pytest.fixture
def imported(monkeypatch, tmp_path):
    first, _second = build_sources(tmp_path / "sources")
    app = start_app(monkeypatch, tmp_path, first)
    route(app)
    return save_start(app)


def converted(draft, table):
    contact = next(b for b in draft.blocks if b.key == "contact_matrix")
    contact = replace(contact, source="This month", asset_hashes=(), asset_captions=(),
                      references=(), text="", rows=(), extra_tables=(table,))
    return replace(draft, blocks=tuple(
        contact if b.key == "contact_matrix" else b for b in draft.blocks))


def test_picture_only_design_offers_contact_conversion(imported):
    assert can_create_contact_fields(imported)


def test_converted_contacts_generate_native_word_with_standard_geometry(imported):
    from app.monthly_report_docx import _build_docx

    draft = converted(imported, ReportTable(CONTACT_COLUMNS, (ROW,)))
    raw = _build_docx(draft)
    document = Document(BytesIO(raw))
    matches = [table for table in document.tables
               if table.rows and tuple(c.text for c in table.rows[0].cells) == CONTACT_COLUMNS]
    assert len(matches) == 1
    table = matches[0]
    assert tuple(c.text for c in table.rows[1].cells) == ROW
    grid = table._tbl.find(qn("w:tblGrid"))
    assert grid is not None
    widths = [int(col.get(qn("w:w"))) for col in grid.findall(qn("w:gridCol"))]
    assert len(widths) == 5 and all(width > 0 for width in widths)
    # Standard layout: Email is the widest column, Phone/Role narrower.
    assert widths[4] == max(widths)


def test_converted_contacts_render_in_pdf(imported, tmp_path):
    from app import pdf_converter
    from app.monthly_report_docx import _build_docx
    import pymupdf as fitz

    draft = converted(imported, ReportTable(CONTACT_COLUMNS, (ROW,)))
    path = tmp_path / "converted.docx"
    path.write_bytes(_build_docx(draft))
    with fitz.open(pdf_converter.convert_to_pdf(path)) as pdf:
        text = "\n".join(page.get_text() for page in pdf)
    # LibreOffice builds wrap narrow columns differently; the check is for the
    # exact cell content, not one renderer's line breaking.
    import re
    compact = re.sub(r"\s+", "", text)
    for value in ("Facility", "Invented Contact", "202-555-0100"):
        assert re.sub(r"\s+", "", value) in compact


def test_contact_rows_on_block_generate_with_standard_geometry(imported):
    from app.monthly_report_docx import _build_docx

    contact = next(b for b in imported.blocks if b.key == "contact_matrix")
    contact = replace(contact, source="This month", asset_hashes=(), asset_captions=(),
                      references=(), text="", rows=(ROW,), extra_tables=())
    draft = replace(imported, blocks=tuple(
        contact if b.key == "contact_matrix" else b for b in imported.blocks))
    document = Document(BytesIO(_build_docx(draft)))
    matches = [table for table in document.tables
               if table.rows and tuple(c.text for c in table.rows[0].cells) == CONTACT_COLUMNS]
    assert len(matches) == 1
    assert tuple(c.text for c in matches[0].rows[1].cells) == ROW


def test_nonstandard_contact_columns_still_refuse(imported):
    from app.monthly_report_docx import _build_docx
    from app.monthly_report_native_layout import NativeLayoutError

    draft = converted(imported, ReportTable(("Facility", "Note"), (("Demo North", "Invented"),)))
    with pytest.raises(NativeLayoutError, match="no native table geometry for contact_matrix"):
        _build_docx(draft)


def test_noncontact_table_without_geometry_still_refuses(imported):
    from app.monthly_report_docx import _build_docx
    from app.monthly_report_native_layout import NativeLayoutError

    roster = next((b for b in imported.blocks if b.key == "subcontractor_matrix"), None)
    table = ReportTable(("Vendor", "Trade"), (("Invented Vendor", "HVAC"),))
    if roster is None:
        from app.monthly_report_model import ResolvedBlock
        roster = ResolvedBlock("subcontractor_matrix", "This month", extra_tables=(table,))
        draft = replace(imported, blocks=(*imported.blocks, roster))
    else:
        roster = replace(roster, source="This month", extra_tables=(table,))
        draft = replace(imported, blocks=tuple(
            roster if b.key == "subcontractor_matrix" else b for b in imported.blocks))
    with pytest.raises(NativeLayoutError, match="no native table geometry for subcontractor_matrix"):
        _build_docx(draft)
