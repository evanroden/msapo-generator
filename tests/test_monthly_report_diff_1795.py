"""#1795 #1796 #1797: raw prior report text, repeated tables, squeezed bands."""
from io import BytesIO

from docx import Document
from docx.oxml.ns import qn

from app import monthly_report_sources as sources
from app.monthly_report_model import ReportPeriod, ReportTable, ResolvedBlock, synthetic_profiles
from app.monthly_report_native_layout import _span_band_row
from app.monthly_report_setup import merge_blocks
from app.monthly_report_structured_uploads import native_update


def _activity(tmp_path, monkeypatch, lines):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    document = Document()
    for line in lines:
        document.add_paragraph(line)
    raw = BytesIO()
    document.save(raw)
    profile = synthetic_profiles()[0]
    content, _ = sources.ingest(profile, "earlier.docx", raw.getvalue())
    return native_update((content,), "activity_summary", profile=profile,
                         period=ReportPeriod(2026, 11))


def test_whole_earlier_report_adds_no_activity_text(tmp_path, monkeypatch):
    block = _activity(tmp_path, monkeypatch, [
        "Operations and Maintenance Monthly Review",
        *(f"Section {n}: Synthetic heading" for n in range(1, 6)),
        "Replaced the failed condensate pump seal."])
    assert not block.text
    assert not block.references


def test_ordinary_work_note_still_adds(tmp_path, monkeypatch):
    block = _activity(tmp_path, monkeypatch, ["Replaced the failed condensate pump seal."])
    assert "condensate pump seal" in block.text


COLUMNS = ("Campus", "Description", "End of Useful Life")


def _block(rows, reference):
    return ResolvedBlock("end_of_life", "This month",
                         extra_tables=(ReportTable(COLUMNS, tuple(rows), reference),),
                         references=(reference,))


def test_same_schedule_from_another_file_is_not_repeated():
    rows = [("Synthetic Campus", f"Pump {n}", "2030") for n in range(8)]
    saved = _block([*rows, ("", "Added by hand", "2031")], "docx:a:1")
    merged = merge_blocks(saved, _block(rows, "docx:b:1"))
    assert merged.extra_tables == saved.extra_tables


def test_different_schedule_still_merges():
    saved = _block([("Synthetic Campus", "Pump 1", "2030")], "docx:a:1")
    merged = merge_blocks(saved, _block([("Synthetic Campus", "Pump 2", "2030")], "docx:b:1"))
    assert len(merged.extra_tables) == 2


def test_campus_heading_spans_the_row():
    table = Document().add_table(rows=2, cols=4)
    for row, values in zip(table.rows, (("SYNTHETIC CAMPUS", "", "", ""), ("1", "", "", ""))):
        for cell, value in zip(row.cells, values):
            cell.text = value
        _span_band_row(row._tr, values, 4)
    assert len(table.rows[0]._tr.findall(qn("w:tc"))) == 1
    assert table.rows[0]._tr.tc_lst[0].grid_span == 4
    assert len(table.rows[1]._tr.findall(qn("w:tc"))) == 4
