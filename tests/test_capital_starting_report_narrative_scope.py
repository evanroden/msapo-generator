"""An older starting report supplies capital register rows, not fresh prose."""
from hashlib import sha256

from docx import Document
import pytest

from app.monthly_report_import import inspect_docx
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_private_build import builtin_plans
from app.monthly_report_sections import section_reviews
from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans, build_starting_import
from tests.conftest import requires_libreoffice

PROFILE = synthetic_profiles()[0]
PERIOD = ReportPeriod(2026, 11)
SITE = PROFILE.facilities[0].title
ROWS = (("Facility", "Equipment", "Recommendation"), (SITE, "TEST Pump", "Keep planned service"))


def _starting_doc(tmp_path, cover, text):
    file = tmp_path / "synthetic-capital.docx"
    doc = Document()
    doc.add_heading(SITE, 0)
    doc.add_paragraph("Monthly Report · " + cover)
    doc.add_heading("9 Priority Capital Renewal List", 1)
    doc.add_paragraph(text)
    table = doc.add_table(rows=2, cols=3)
    for row, values in zip(table.rows, ROWS):
        for cell, value in zip(row.cells, values):
            cell.text = value
    doc.save(file)
    original = sha256(file.read_bytes()).hexdigest()
    inspection = inspect_docx(file)
    analysis = analyze_starting_report(inspection, PROFILE, PERIOD)
    plans = automatic_section_plans(inspection, analysis)
    text_item = next(item for item in inspection.items if item.text == text)
    table_item = next(item for item in inspection.items if item.kind == "table")
    return file, original, inspection, analysis, plans, text_item, table_item


@pytest.mark.parametrize("text", (
    "October 2026: the prior synthetic capital inspection finished.",
    "October 2026: prior pump check. November 2026: planned follow-up.",
    "An undated update from the old report, with no evidence it was refreshed.",
    "A work note mentions November 2026 but is from the prior report.",
))
def test_old_starting_report_keeps_standing_capital_rows_without_monthly_prose(tmp_path, text):
    file, original, inspection, analysis, plans, note, table = _starting_doc(tmp_path, "October 2026", text)
    assert analysis.source_period == (2026, 10)
    assert analysis.site_relation == "same"
    capital = plans["capital"]
    assert capital["approved"] and not capital["questions"]
    assert any("starting report" in msg for msg in capital["auto_notes"])
    assert note.id not in capital["selected"] and note.id not in capital["texts"]
    assert table.id in capital["selected"]
    ready = builtin_plans(section_reviews(inspection), plans, inspection, analysis.site_relation)
    assert ready is not None
    mapped, _ = build_starting_import(file, inspection, ready, profile=PROFILE, period=PERIOD)
    capital_block = next(block for block in mapped.blocks if block.key == "capital_renewal")
    assert not capital_block.text
    imported = capital_block.extra_tables[0]
    assert imported.columns == ROWS[0] and imported.rows == ROWS[1:]
    assert sha256(file.read_bytes()).hexdigest() == original


def test_same_month_starting_report_keeps_narrative_control(tmp_path):
    fresh = "November 2026: synthetic pump inspection complete."
    _, _, _, analysis, plans, note, table = _starting_doc(tmp_path, "November 2026", fresh)
    capital = plans["capital"]
    assert analysis.source_period == (2026, 11)
    assert capital["approved"] and not capital["questions"]
    assert note.id in capital["selected"] and capital["texts"][note.id] == fresh
    assert table.id in capital["selected"]


def _native_rollover(tmp_path, *, unique_spacers=False):
    from docx.shared import Pt
    from app.monthly_report_import import imported_draft
    file = tmp_path / 'rollover-native.docx'
    doc = Document()
    doc.add_heading(SITE, 0)
    doc.add_paragraph('Monthly Report · October 2026')
    doc.add_heading('9 Priority Capital Renewal List', 1)
    for i in range(70):
        doc.add_paragraph(f'Synthetic old finding {i}: earlier chiller readings were checked.')
    if unique_spacers:
        spacer = doc.add_paragraph()
        spacer.paragraph_format.space_after = Pt(43)
        protected = doc.add_paragraph('Synthetic prior note on an explicit break.')
        protected.paragraph_format.page_break_before = True
    table = doc.add_table(rows=2, cols=3)
    for row, values in zip(table.rows, ROWS):
        for cell, value in zip(row.cells, values):
            cell.text = value
    doc.save(file)
    inspection = inspect_docx(file)
    analysis = analyze_starting_report(inspection, PROFILE, PERIOD)
    plans = automatic_section_plans(inspection, analysis)
    mapped, _ = build_starting_import(file, inspection, plans.values(), profile=PROFILE, period=PERIOD)
    return file, imported_draft(PROFILE, PERIOD, 'Synthetic Reviewer', mapped)


@requires_libreoffice
@pytest.mark.parametrize('section', [None, 'capital'])
def test_native_previous_capital_prose_loses_line_boxes_without_losing_current_work(tmp_path, section):
    from dataclasses import replace
    from io import BytesIO
    import pymupdf
    from app.monthly_report_native_layout import build_native_docx
    from app.pdf_converter import convert_to_pdf

    path, draft = _native_rollover(tmp_path)
    original = path.read_bytes()
    current = 'November: Verified the current synthetic chiller reading.'
    block = next(block for block in draft.blocks if block.key == 'capital_renewal')
    # Keep a real current edit in the source typography, rather than deleting
    # the first stale paragraph after the native writer reused it as an anchor.
    draft = replace(draft, blocks=tuple(replace(b, text=current, source='This month')
                                         if b is block else b for b in draft.blocks))
    raw = build_native_docx(draft, path, section_key=section)
    native = Document(BytesIO(raw))
    assert not any(p.style.name == 'Normal' and not p.text for p in native.paragraphs)
    assert sum(p.text == current for p in native.paragraphs) == 1
    assert len(native.tables) == 1
    output = tmp_path / 'result.docx'
    output.write_bytes(raw)
    with pymupdf.open(convert_to_pdf(output)) as pdf:
        assert len(pdf) == 1
        text = pdf[0].get_text()
        assert 'Priority Capital Renewal List' in text and 'TEST Pump' in text and current in text
        assert 'Synthetic old finding' not in text
    assert path.read_bytes() == original


def test_native_rollover_keeps_intentional_blank_line_and_explicit_break(tmp_path):
    from io import BytesIO
    from app.monthly_report_native_layout import build_native_docx

    path, draft = _native_rollover(tmp_path, unique_spacers=True)
    native = Document(BytesIO(build_native_docx(draft, path, section_key='capital')))
    assert any(not p.text and p.paragraph_format.space_after and p.paragraph_format.space_after.pt == 43
               for p in native.paragraphs)
    assert any(not p.text and p.paragraph_format.page_break_before for p in native.paragraphs)
    assert not any('Synthetic prior note' in p.text for p in native.paragraphs)
    assert len(native.tables) == 1


CARD = """
from pathlib import Path
import streamlit as st
from app.monthly_report_import import inspect_docx
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_section_ui import _section_card
from app.monthly_report_sections import section_reviews
from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans
period = ReportPeriod(2026, st.session_state.month)
profile = synthetic_profiles()[0]
path = Path(st.session_state.path)
inspection = inspect_docx(path)
analysis = analyze_starting_report(inspection, profile, period)
if st.session_state.get('seed_month') != period.month:
    st.session_state.plans = automatic_section_plans(inspection, analysis)
    st.session_state.seed_month = period.month
def field(key, default):
    st.session_state.setdefault(key, default)
    return key
capital = next(s for s in section_reviews(inspection) if s.key == 'capital')
_section_card(capital, path, inspection, period, 'rollover-test', field, st.session_state.plans,
              True, profile=profile)
"""


@requires_libreoffice
def test_ordinary_capital_card_keep_edit_omit_reseed_and_snapshot(monkeypatch, tmp_path):
    from app.monthly_report_import import imported_draft
    from app.monthly_report_library import draft_from_dict, shared_draft_dict
    from app.monthly_report_native_layout import build_native_docx
    from app.monthly_report_start_replay import merge_starting_drafts
    from app.pdf_converter import convert_to_pdf
    import app.monthly_report_section_ui as section_ui
    from streamlit.testing.v1 import AppTest
    import pymupdf

    path, _ = _native_rollover(tmp_path)
    inspection = inspect_docx(path)
    original = path.read_bytes()
    marker = 'capital-rollover-omit:v1:'
    edited_value = 'Keep reviewed synthetic service'
    old_grid = section_ui._grid
    def grid(key, rows, **kwargs):
        if 'rollover-test_section_capital_table_' in key:
            return [{**row, 'Recommendation': edited_value} for row in rows]
        return old_grid(key, rows, **kwargs)
    monkeypatch.setattr(section_ui, '_grid', grid)
    app = AppTest.from_string(CARD, default_timeout=30)
    app.session_state.path = str(path)
    app.session_state.month = 11
    app.run()
    assert not app.exception
    keep = app.session_state.plans['capital']
    assert keep['approved'] and len(keep['prior_capital_notes']) == 70
    assert keep['prior_capital_source_period'] == (2026, 10) and keep['auto_notes']
    app.radio[0].set_value('Edit text or change pictures').run()
    assert not app.exception
    app.run()
    assert app.session_state.plans['capital']['approved']
    mapped, _ = build_starting_import(path, inspection, app.session_state.plans.values(), profile=PROFILE, period=PERIOD)
    draft = merge_starting_drafts(None, imported_draft(PROFILE, PERIOD, 'Synthetic Reviewer', mapped))
    # Use the production snapshot codec, without writing to a saved library.
    draft = draft_from_dict(shared_draft_dict(draft))
    block = next(b for b in draft.blocks if b.key == 'capital_renewal')
    assert sum(ref.startswith(marker) for ref in block.references) == 70
    assert block.extra_tables[0].rows[0][-1] == edited_value
    for label, section in [('full', None), ('section', 'capital')]:
        output = tmp_path / (label + '.docx')
        output.write_bytes(build_native_docx(draft, path, section_key=section))
        with pymupdf.open(convert_to_pdf(output)) as pdf:
            assert len(pdf) == 1
            text = ' '.join(pdf[0].get_text().split())
            assert text.count('TEST Pump') == 1 and edited_value in text
            assert 'Synthetic old finding' not in text
    app.radio[0].set_value('Leave this section out').run()
    assert not app.exception and app.session_state.plans['capital']['omit']
    mapped, _ = build_starting_import(path, inspection, app.session_state.plans.values(), profile=PROFILE, period=PERIOD)
    assert not any(ref.startswith(marker) for b in mapped.blocks for ref in b.references)
    app.radio[0].set_value('Keep and review').run()
    assert len(app.session_state.plans['capital']['prior_capital_notes']) == 70
    app.session_state.month = 10
    app.run()
    assert not app.exception and not app.session_state.plans['capital'].get('prior_capital_notes')
    assert path.read_bytes() == original


def test_capital_rollover_does_not_remove_inherited_page_break(tmp_path):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from app.monthly_report_native_capital_rollover import disposable_paragraph

    doc = Document()
    paragraph = doc.add_paragraph('Synthetic body paragraph.')
    assert disposable_paragraph(paragraph._p, doc)
    defaults = doc.styles.element.find(qn('w:docDefaults'))
    props = defaults.find(qn('w:pPrDefault')).find(qn('w:pPr'))
    props.append(OxmlElement('w:pageBreakBefore'))
    assert not disposable_paragraph(paragraph._p, doc)


@pytest.mark.parametrize('bad_caption', (
    'Figure 2: October 2026: the chiller inspection finished and all work orders were closed.',
    'Figure 2: The technician found a cracked casing and logged a follow-up.',
    'Figure 2: Cracked casing findings and follow-up',
))
def test_exact_capital_artwork_caption_is_not_monthly_prose(tmp_path, bad_caption):
    from dataclasses import replace
    from io import BytesIO
    from PIL import Image
    from app.monthly_report_native_layout import build_native_docx

    path = tmp_path / 'caption-capital.docx'
    picture = BytesIO()
    Image.new('RGB', (168, 166), (17, 143, 53)).save(picture, format='PNG')
    picture.seek(0)
    doc = Document()
    doc.add_heading(SITE, 0)
    doc.add_paragraph('Monthly Report · October 2026')
    doc.add_heading('9 Priority Capital Renewal List', 1)
    doc.add_paragraph().add_run().add_picture(picture)
    doc.add_paragraph('Figure 1: Standing chiller diagram', style='Caption')
    doc.add_paragraph()  # preserve explicit separation between two figures
    second = BytesIO()
    Image.new('RGB', (168, 166), (204, 94, 20)).save(second, format='PNG')
    second.seek(0)
    doc.add_paragraph().add_run().add_picture(second)
    doc.add_paragraph(bad_caption, style='Caption')
    doc.add_paragraph('Synthetic old finding was not current.')
    table = doc.add_table(rows=2, cols=3)
    for row, values in zip(table.rows, ROWS):
        for cell, value in zip(row.cells, values):
            cell.text = value
    doc.save(path)
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, PROFILE, PERIOD)
    caption, rejected = [i for i in inspection.items if i.note == 'Native Capital artwork caption']
    art, second_art = [i for i in inspection.items if i.kind == 'image']
    assert analysis.prior_capital_captions == ((caption.id, art.id),)
    assert caption.id not in analysis.prior_capital_notes and rejected.id in analysis.prior_capital_notes
    plans = automatic_section_plans(inspection, analysis)
    assert {caption.id, art.id, second_art.id} <= set(plans['capital']['selected'])
    assert rejected.id not in plans['capital']['selected']
    mapped, _ = build_starting_import(path, inspection, plans.values(), profile=PROFILE, period=PERIOD)
    from app.monthly_report_import import imported_draft
    draft = imported_draft(PROFILE, PERIOD, 'Synthetic Reviewer', mapped)
    blobs = dict(mapped.assets)
    native_bytes = build_native_docx(draft, path, section_key='capital', asset_loader=blobs.__getitem__)
    native = Document(BytesIO(native_bytes))
    import os
    if evidence := os.environ.get('MSAPO_R01_EVIDENCE_DIR'):
        import pymupdf
        from pathlib import Path
        from app.pdf_converter import convert_to_pdf
        native_path = tmp_path / 'caption-native.docx'
        native_path.write_bytes(native_bytes)
        with pymupdf.open(convert_to_pdf(native_path)) as pdf:
            page = next(page for page in pdf if 'Standing chiller diagram' in page.get_text())
            page.get_pixmap(matrix=pymupdf.Matrix(1.25, 1.25)).save(Path(evidence) / 'caption.png')
    assert any('Standing chiller diagram' in para.text for para in native.paragraphs)
    assert not any('Synthetic old finding' in para.text for para in native.paragraphs)
    assert not any(bad_caption in para.text for para in native.paragraphs)
    assert len(native.inline_shapes) == 2
