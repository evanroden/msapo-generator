"""Numbered source headings retain their original display and agreement cells."""
from types import SimpleNamespace

from docx import Document
import pytest
from streamlit.testing.v1 import AppTest

from app.monthly_report_model import ReportTable
from app.monthly_report_roster_pagination import keep_contact_groups
from app.monthly_report_vendor_groups import canonical_vendor_heading, grouped_vendor_contacts


def test_numbered_agreement_heading_keeps_source_cells_and_rejects_ambiguity():
    item = SimpleNamespace(rows=(('Vendor', 'MSA (5)'), ('Mechanical', ''),
                                 ('Synthetic vendor', 'X')), merged_title_rows=(1,))
    assert grouped_vendor_contacts(item) == ReportTable(
        ('Discipline', 'Vendor', 'MSA (5)'), (('Mechanical', 'Synthetic vendor', 'X'),))
    ambiguous = SimpleNamespace(rows=(('Vendor', 'MSA', 'MSA (5)'),
        ('Mechanical', '', ''), ('Synthetic vendor', 'X', '')), merged_title_rows=(1,))
    assert grouped_vendor_contacts(ambiguous) is None
    assert canonical_vendor_heading('MSA (current)') == 'msa (current)'


@pytest.mark.parametrize(('heading', 'kept'), [('MSA', True), ('MSA (5)', True), ('MSA (current)', False)])
def test_numbered_heading_keeps_contact_name_and_phone_with_vendor(heading, kept):
    table = Document().add_table(rows=4, cols=3)
    for row, values in zip(table.rows, (
        ('Discipline', 'Vendor', heading), ('Mechanical', 'Synthetic vendor', 'X'),
        ('Contact Name', 'Synthetic person', ''), ('Contact Number', '555-0101', ''),
    )):
        for cell, value in zip(row.cells, values):
            cell.text = value
    keep_contact_groups(table, ('Discipline', 'Vendor', heading))
    assert bool(table.rows[1].cells[0].paragraphs[0].paragraph_format.keep_with_next) is kept
    assert bool(table.rows[2].cells[0].paragraphs[0].paragraph_format.keep_with_next) is kept
    assert table.rows[0].cells[2].text == heading


def test_vendor_editor_explains_numbered_agreement_heading():
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_visual_ui import _contact_rows
def field(key, value):
    st.session_state.setdefault(key, value)
    return key
_contact_rows(('Vendor', 'MSA (5)'), (('Synthetic vendor', 'X'),), 'synthetic', field, vendor=True)
''')
    app.run()
    assert not app.exception
    agreement = next(widget for widget in app.text_input if widget.label == 'Agreement status (MSA)')
    assert agreement.value == 'X'
