"""Touching tables with different columns stay separate in Word (#1780 item 1).

Word joins two tables with no paragraph between them. The covered-asset list
placed straight after the three-column Capital Renewal table then printed on
the capital table's columns, as empty-looking rows under the wrong headings.
Synthetic data only.
"""
from io import BytesIO

from docx import Document
from docx.oxml.ns import qn

from app.monthly_report_docx import _build_docx
from app.monthly_report_model import (
    BlockSpec, Facility, ReportDraft, ReportPeriod, ReportProfile, ReportTable, ResolvedBlock, SectionSpec,
)
from app.monthly_report_table_separation import separate_adjacent_tables

CAPITAL = SectionSpec("capital", "9", "Priority Capital Renewal List", (
    BlockSpec("capital_renewal", "table", columns=()), BlockSpec("end_of_life", "table", columns=())))
ITEMS = ReportTable(("Equipment Description", "End of Useful Life", "Summary of deficiency"), (
    ("No November 2026 recommendations are included in this report.", "", ""),), "synthetic:capital")
ASSETS = ReportTable(("Campus", "Description", "Designation", "Capacity", "Units", "End of Useful Life", "O&M Option"),
                     tuple(("North Campus", f"Synthetic pump {n}", f"P-{n}", "10", "HP", "2031", "A")
                           for n in range(1, 41)), "synthetic:assets")


def _draft():
    profile = ReportProfile("Synthetic separation", "synthetic-separation", "Synthetic separation report",
                            (Facility("north", "North Campus"),))
    blocks = (ResolvedBlock("capital_renewal", "Library", extra_tables=(ITEMS,)),
              ResolvedBlock("end_of_life", "Library", extra_tables=(ASSETS,)))
    return ReportDraft(profile, ReportPeriod(2026, 11), "Synthetic reviewer", (CAPITAL,), blocks)


def _width(table):
    return len(table.find(qn("w:tblGrid")).findall(qn("w:gridCol")))


def test_asset_list_does_not_join_the_capital_table():
    body = Document(BytesIO(_build_docx(_draft()))).element.body
    tables = list(body.iterchildren(qn("w:tbl")))
    asset = next(t for t in tables if "Synthetic pump 1" in "".join(x.text or "" for x in t.iter(qn("w:t"))))
    assert _width(asset) == 7
    previous = asset.getprevious()
    assert previous.tag == qn("w:p")
    for table in tables:
        following = table.getnext()
        assert following is None or following.tag != qn("w:tbl") or _width(following) == _width(table)


def _table(columns, text):
    table = Document().add_table(rows=1, cols=columns)
    table.cell(0, 0).text = text
    return table._tbl


def test_same_width_continuation_still_joins():
    document = Document()
    body = document.element.body
    first, continuation, other = _table(3, "RFI 1"), _table(3, "RFI 16"), _table(7, "Asset")
    for table in (first, continuation, other):
        body.insert(len(body) - 1, table)
    assert separate_adjacent_tables(body) == 1
    assert first.getnext() is continuation
    assert continuation.getnext().tag == qn("w:p") and continuation.getnext().getnext() is other
