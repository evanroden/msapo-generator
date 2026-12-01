"""Headerless continuation tables render folded into their header table (#1256).

A source table split across pages imports as one table with the column
header plus continuation fragments that repeat the row shape without the
header. The renderer used to skip headerless extra tables, silently losing
their rows. Synthetic data only.
"""

from dataclasses import replace
from io import BytesIO

from docx import Document

from app.monthly_report_docx import generate_report
from app.monthly_report_model import (
    ReportPeriod, ReportTable, ResolvedBlock, fold_continuation_tables,
    synthetic_draft, synthetic_profiles)

HEADERED = ReportTable(("Facility", "Required capacity", "Units"),
                       (("Demo North", "1200", "tons"),), "synthetic:rfi:1")
CONTINUATION = ReportTable((), (("Demo North", "40000", "lb/hr"),
                                ("Demo South", "800", "tons")), "synthetic:rfi:2")
MISMATCHED = ReportTable((), (("lone value",),), "synthetic:rfi:3")


def _rfi_draft(tmp_path, monkeypatch, extra_tables):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9))
    spec_key = next(b for s in draft.sections if s.key == "rfi" for b in s.blocks).key
    block = ResolvedBlock(spec_key, "Library",
                          extra_tables=tuple(extra_tables),
                          references=tuple(t.reference for t in extra_tables))
    draft = replace(draft,
                    sections=tuple(replace(s, included=True) if s.key == "rfi" else s
                                   for s in draft.sections))
    return replace(draft, blocks=tuple(b for b in draft.blocks if b.key != spec_key) + (block,))


def _rendered_rows(draft):
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    doc = Document(BytesIO(package.docx))
    return [[cell.text for cell in row.cells] for table in doc.tables for row in table.rows]


def test_continuation_rows_render_under_their_header(tmp_path, monkeypatch):
    rows = _rendered_rows(_rfi_draft(tmp_path, monkeypatch, (HEADERED, CONTINUATION)))
    assert ["Demo North", "40000", "lb/hr"] in rows
    assert ["Demo South", "800", "tons"] in rows


def test_unfoldable_headerless_table_still_blocks_generation(tmp_path, monkeypatch):
    import pytest
    with pytest.raises(ValueError, match="no column headings"):
        _rendered_rows(_rfi_draft(tmp_path, monkeypatch, (HEADERED, MISMATCHED)))


def test_fold_helper_preserves_header_identity_and_merges_rows():
    folded = fold_continuation_tables((HEADERED, CONTINUATION, MISMATCHED))
    assert len(folded) == 2
    assert folded[0].reference == "synthetic:rfi:1"
    assert folded[0].columns == HEADERED.columns
    assert folded[0].rows == HEADERED.rows + CONTINUATION.rows
    assert folded[1].reference == "synthetic:rfi:3"
