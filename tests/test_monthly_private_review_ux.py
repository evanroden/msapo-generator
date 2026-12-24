"""Private-copy review UX: readable blockers, in-panel org chart binding, and preserved PDF decisions."""
from dataclasses import replace
from io import BytesIO

from PIL import Image
import pymupdf
from streamlit.testing.v1 import AppTest

from app.monthly_report_designs import BUILTIN_PREFIX
from app.monthly_report_library import asset_reference
from app.monthly_report_model import (
    BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, SectionSpec, default_sections,
    synthetic_profiles,
)
from app.monthly_report_staged_private_ui import _format_pages


def _png_bytes(color='#15382c'):
    out = BytesIO()
    Image.new('RGB', (120, 90), color).save(out, format='PNG')
    return out.getvalue()


def _pdf_upload(name, text, file_id):
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((40, 60), text)
        raw = pdf.tobytes()
    item = BytesIO(raw)
    item.name = name
    item.file_id = file_id
    item.size = len(raw)
    return item


def test_format_pages_helper():
    assert _format_pages(()) == ''
    assert _format_pages((1,)) == '1'
    assert _format_pages((1, 2, 3, 5, 7, 8)) == '1-3, 5, 7-8'


def test_private_check_hides_raw_org_chart_key_and_offers_in_panel_contact_binding(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    org_section = next(s for s in default_sections() if s.key == 'organization')
    pic = _png_bytes()
    ref = asset_reference(pic, 'png')
    contact_block = ResolvedBlock('contact_matrix', 'Last month', asset_hashes=(ref,))
    base = ReportDraft(profile, ReportPeriod(2026, 9), 'Synthetic Operator', (org_section,), (contact_block,))

    at = AppTest.from_string('''
import streamlit as st
from app.monthly_report_staged_private_ui import render
render(st, 'synthetic-org-scope', lambda: (st.session_state['base'], st.session_state['assets']),
       container_key='synthetic_org_private')
''', default_timeout=30)
    at.session_state['base'] = base
    at.session_state['assets'] = ((ref, pic),)
    at.run()

    button = lambda label: next(b for b in at.button if b.label == label)
    button('Start a private copy').click().run()
    assert not at.exception
    assert any('Check carried pictures' in c.value for c in at.caption)

    button('Check this private copy').click().run()
    errors = [e.value for e in at.error]
    assert not any('Resolve required block: org_chart' in msg for msg in errors)
    assert any('Organization chart is required' in msg for msg in errors)
    assert button('Create private Word and PDF').disabled

    # Review the carried contact picture, then bind it to Organization chart in-panel.
    prefix = at.session_state['_monthly_staged_private_active']['prefix']
    at.session_state[prefix + '_carried_pictures'] = True
    at.run()
    at.session_state[prefix + '_carried_pictures'] = True
    button('Use these reviewed pictures').click().run()
    assert not at.exception
    bind_btn = button('Use the reviewed contact picture as Organization chart in this copy')
    bind_btn.click().run()
    assert not at.exception
    assert any('Organization chart: populated from the reviewed picture' in c.value for c in at.caption)

    button('Check this private copy').click().run()
    assert not at.exception and not at.error, [e.value for e in at.error]
    if any(c.label == 'I checked these warnings' for c in at.checkbox):
        next(c for c in at.checkbox if c.label == 'I checked these warnings').check().run()
    assert not button('Create private Word and PDF').disabled


def test_private_pdf_switch_preserves_saved_disposition_and_surfaces_reset_notice(monkeypatch, tmp_path):
    import streamlit as st
    from app import reference_preview

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(reference_preview, 'render_reference', lambda **kwargs: None)
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    water_section = next(s for s in default_sections() if s.key == 'water')
    activity_section = SectionSpec('activity', '2', 'Activity', (
        BlockSpec('activity_summary', 'rich_text'),
        BlockSpec('improvements', 'pdf_pages'),
    ))
    base = ReportDraft(
        profile, ReportPeriod(2026, 9), 'Synthetic Operator',
        (activity_section, water_section),
        (ResolvedBlock('activity_summary', 'This month', text='Reviewed synthetic activity.'),),
    )
    first = _pdf_upload('first-water.pdf', 'September 10, 2026: Pump water test checked.', 'fid-1')
    second = _pdf_upload('second-water.pdf', 'September 11, 2026: Boiler water test checked.', 'fid-2')
    uploads_box = {'files': [first, second]}
    monkeypatch.setattr(st, 'file_uploader', lambda *args, **kwargs: list(uploads_box['files']))

    at = AppTest.from_string('''
import streamlit as st
from app.monthly_report_staged_private_ui import render
render(st, 'synthetic-pdf-scope', lambda: (st.session_state['base'], ()),
       container_key='synthetic_pdf_private')
''', default_timeout=30)
    at.session_state['base'] = base
    at.run()

    button = lambda label: next(b for b in at.button if b.label == label)
    button('Start a private copy').click().run()
    # Before reading files, Check is disabled with an explicit explanation.
    assert button('Check this private copy').disabled
    assert any('Click Read the current files before checking' in c.value for c in at.caption)

    button('Read the current files').click().run()
    state = at.session_state['_monthly_staged_private_active']
    by_name = {c.source.filename: c.source.id for c in state['intake'].contents}
    first_id, second_id = by_name['first-water.pdf'], by_name['second-water.pdf']

    picker = lambda: next(box for box in at.selectbox if box.label == 'PDF pages to review')
    picker().set_value(first_id).run()
    next(box for box in at.selectbox if box.label == 'Add checked pages to').set_value('water_reports').run()
    site_boxes = [m for m in at.multiselect if m.label == 'Sites this PDF covers']
    if site_boxes:
        site_boxes[0].select(profile.facilities[0].key).run()
    next(inp for inp in at.text_input if inp.label == 'Checked pages').set_value('1').run()
    button('Use these reviewed pages').click().run()

    assert first_id in at.session_state['_monthly_staged_private_active']['selections']
    assert any('first-water.pdf' in c.value and 'Pages 1 → Water treatment' in c.value for c in at.caption)

    # Switch to second PDF and back to first PDF: saved selection must stay intact.
    picker().set_value(second_id).run()
    assert first_id in at.session_state['_monthly_staged_private_active']['selections']
    picker().set_value(first_id).run()
    assert first_id in at.session_state['_monthly_staged_private_active']['selections']
    assert next(inp for inp in at.text_input if inp.label == 'Checked pages').value == '1'
    assert next(box for box in at.selectbox if box.label == 'Add checked pages to').value == 'water_reports'

    # Changing the uploaded file set must make reset explicit.
    uploads_box['files'] = [first]
    at.run()
    assert not at.session_state['_monthly_staged_private_active']['selections']
    assert any('uploaded file list changed' in w.value for w in at.warning)
