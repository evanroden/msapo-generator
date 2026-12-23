"""Source review to Maintenance/Activity publication, with safe editing."""
from dataclasses import replace

import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library, monthly_report_sources as sources
from app import monthly_report_work_order_review_flow as flow
from app.monthly_report_maintenance_workflow import (
    check_binding, classify_unknown, correct, preview, publish, remove,
)
from app.monthly_report_model import (
    Facility, ReportDraft, ReportPeriod, ReportProfile, ReportTable, ResolvedBlock,
    default_sections,
)


def prepared(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = ReportProfile('Synthetic contract', 'maintenance-workflow', 'Two sites', (
        Facility('north', 'Example North', ('North',)),
        Facility('south', 'Example South', ('South',))), scope_type='multi_site')
    raw = (b'Work Order,Site,Received Date,Closed Date,Status,Type,Area,Description,Asset Tag,Performed By\n'
           b'N-1,North,2026-08-25,2026-09-02,Closed,Repair,Plant,Inspect pump,P-1,ENFRA\n'
           b'S-1,South,2026-09-03,2026-09-04,Closed,Repair,Roof,Repair valve,V-1,Leased staff\n'
           b'N-2,North,2026-09-05,2026-09-06,Closed,Repair,Plant,Check gauge,G-1,\n'
           b'N-3,North,2026-09-05,2026-09-06,Closed,PM,Plant,Inspect AHU,A-1,ENFRA\n')
    content, _ = sources.ingest(profile, 'synthetic-workorders.csv', raw)
    manual = ReportTable(('Manual',), (('Keep existing',),), 'manual')
    draft = ReportDraft(profile, ReportPeriod(2026, 9), 'Synthetic AM', default_sections(), (
        ResolvedBlock('work_orders', 'This month'),
        ResolvedBlock('service_calls', 'This month', extra_tables=(manual,))),
        synthetic=True, sources=(content.source,))
    bundle = flow.prepare_bundle(draft, content)
    return flow.store_bundle(draft, bundle), content, bundle, raw, manual


def expected_blocks(draft):
    blocks = {b.key: b for b in draft.blocks}
    return {key: blocks.get(key, ResolvedBlock(key, 'This month')).fingerprint
            for key in ('work_orders', 'service_calls')}


def include(draft, bundle, confirmed=True):
    return publish(draft, bundle, expected_revision=flow.revision(bundle),
        expected_blocks=expected_blocks(draft), index=0, confirmed=confirmed)


def test_one_export_routes_onsite_and_vendor_without_guessing(tmp_path, monkeypatch):
    draft, content, bundle, raw, manual = prepared(tmp_path, monkeypatch)
    first = preview(draft, bundle, 0)
    assert [row.work_order for row in first.needs_review] == ['N-2']
    with pytest.raises(ValueError, match='Confirm'):
        classify_unknown(draft, bundle, index=0, site='north', performer='ENFRA onsite', confirmed=False)
    with pytest.raises(ValueError, match='Resolve every candidate'):
        include(draft, bundle)
    classified = classify_unknown(draft, bundle, index=0, site='north', performer='ENFRA onsite', confirmed=True)
    draft = flow.store_bundle(draft, classified, expected_revision=flow.revision(bundle))
    result = include(draft, classified)
    blocks = {b.key: b for b in result.blocks}
    assert blocks['service_calls'].extra_tables[0] == manual
    assert [row[0] for row in blocks['service_calls'].extra_tables[-1].rows] == ['N-1', 'N-2']
    assert [row[0] for row in blocks['work_orders'].extra_tables[-1].rows] == ['S-1']
    assert all('N-3' not in row for block in blocks.values() for table in block.extra_tables for row in table.rows)
    assert sources.source_bytes(profile=result.profile, source=content.source) == raw
    assert check_binding(result) is None
    saved = flow.saved_bundle(result, content.source.id, 'workorders')
    assert include(result, saved) == result
    library.save_profile(result.profile, expected_revision=0, actor='Synthetic AM', confirmed=True)
    library.save_snapshot(result, expected_revision=0)
    reopened = library.load_snapshot(result.profile.contract, result.profile.key, result.period).draft
    assert reopened == result and check_binding(reopened) is None


def test_later_review_or_manual_edit_is_never_silently_overwritten(tmp_path, monkeypatch):
    draft, content, bundle, _, _ = prepared(tmp_path, monkeypatch)
    classified = classify_unknown(draft, bundle, index=0, site='north', performer='ENFRA onsite', confirmed=True)
    draft = flow.store_bundle(draft, classified, expected_revision=flow.revision(bundle))
    result = include(draft, classified)
    saved = flow.saved_bundle(result, content.source.id, 'workorders')
    row = preview(result, saved, 0).candidates[0]
    changed = correct(result, saved, index=0, row_key=row.key,
        changes={'area': 'Changed plant', 'task': row.task, 'tag': row.tag, 'performer': 'ENFRA onsite'})
    pending = flow.store_bundle(result, changed, expected_revision=flow.revision(saved))
    assert check_binding(pending)
    from app.monthly_report_checks import preflight
    assert any(item.code == 'maintenance_source' and item.blocking for item in preflight(pending))
    refreshed = include(pending, changed)
    assert check_binding(refreshed) is None
    service = next(b for b in refreshed.blocks if b.key == 'service_calls')
    assert service.extra_tables[-1].rows[0][2] == 'Example North — Changed plant'
    latest = flow.saved_bundle(refreshed, content.source.id, 'workorders')
    altered_table = replace(service.extra_tables[-1], rows=(('Manual edit', '2026-09-02', '', '', ''),))
    altered = replace(service, extra_tables=(*service.extra_tables[:-1], altered_table))
    edited = replace(refreshed, blocks=tuple(altered if b.key == 'service_calls' else b for b in refreshed.blocks))
    assert check_binding(edited)
    with pytest.raises(ValueError, match='edited or removed'):
        include(edited, latest)
    assert next(b for b in edited.blocks if b.key == 'service_calls').extra_tables[-1] == altered_table
    with pytest.raises(ValueError, match='rows were edited'):
        remove(edited, latest, expected_revision=flow.revision(latest),
               expected_blocks=expected_blocks(edited), index=0, confirmed=True)
    manual_result = remove(edited, latest, expected_revision=flow.revision(latest),
        expected_blocks=expected_blocks(edited), index=0, confirmed=True, keep_manual=True)
    assert next(b for b in manual_result.blocks if b.key == 'service_calls').extra_tables[-1] == altered_table
    assert check_binding(manual_result) is None


def test_visible_source_workspace_requires_performer_confirmation(tmp_path, monkeypatch):
    draft, content, _, _, _ = prepared(tmp_path, monkeypatch)
    script = """
import streamlit as st
from app.monthly_report_work_order_review_ui import render_reviewed_rows
draft = st.session_state['draft']
draft, blocks = render_reviewed_rows(draft, {b.key:b for b in draft.blocks}, 'maintenance-ui', st.session_state['content'])
st.session_state['draft'] = draft
"""
    app = AppTest.from_string(script, default_timeout=20)
    app.session_state['draft'] = draft
    app.session_state['content'] = content
    app.run()
    assert not app.exception
    next(w for w in app.checkbox if w.label == 'Review this file for Maintenance').check().run()
    button = next(b for b in app.button if b.label == 'Include reviewed Maintenance and vendor work')
    assert not button.disabled
    next(w for w in app.checkbox if w.label.startswith('I reviewed the completed non-PM rows')).check()
    button.click().run()
    assert any('Resolve every candidate' in warning.value for warning in app.warning)
    assert next(b for b in app.session_state['draft'].blocks if b.key == 'work_orders').extra_tables == ()
    next(w for w in app.selectbox if w.label == 'Verified performer for unclassified rows at this site').select('ENFRA onsite')
    next(w for w in app.checkbox if w.label.startswith('I verified this performer')).check()
    next(b for b in app.button if b.label == 'Classify unclassified performers').click().run()
    assert not app.exception
    next(w for w in app.checkbox if w.label.startswith('I reviewed the completed non-PM rows')).check()
    next(b for b in app.button if b.label == 'Include reviewed Maintenance and vendor work').click().run()
    assert not app.exception
    result = app.session_state['draft']
    assert check_binding(result) is None
    assert len(next(b for b in result.blocks if b.key == 'service_calls').extra_tables[-1].rows) == 2


def test_partial_publication_holds_the_whole_unresolved_site_and_refreshes(tmp_path, monkeypatch):
    draft, content, bundle, _, manual = prepared(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match='Resolve every candidate'):
        include(draft, bundle)
    partial = publish(draft, bundle, expected_revision=flow.revision(bundle),
        expected_blocks=expected_blocks(draft), index=0, confirmed=True, partial_confirmed=True)
    blocks = {b.key: b for b in partial.blocks}
    assert blocks['service_calls'].extra_tables == (manual,)
    assert [row[0] for row in blocks['work_orders'].extra_tables[0].rows] == ['S-1']
    notice = blocks['work_orders'].extra_tables[-1]
    assert notice.columns == ('Facility', 'Work-order source review status')
    assert notice.rows == (('Example North', 'Rows from this work-order source table are withheld pending review.'),)
    saved = flow.saved_bundle(partial, content.source.id, 'workorders')
    assert saved['maintenance_projection']['publication']['withheld_sites'] == ['north']
    assert check_binding(partial) is None
    library.save_profile(partial.profile, expected_revision=0, actor='Synthetic AM', confirmed=True)
    library.save_snapshot(partial, expected_revision=0)
    reopened = library.load_snapshot(partial.profile.contract, partial.profile.key, partial.period).draft
    assert reopened == partial and check_binding(reopened) is None
    classified = classify_unknown(reopened, saved, index=0, site='north', performer='ENFRA onsite', confirmed=True)
    changed = flow.store_bundle(reopened, classified, expected_revision=flow.revision(saved))
    assert check_binding(changed)
    complete = include(changed, classified)
    assert check_binding(complete) is None
    blocks = {b.key: b for b in complete.blocks}
    assert [row[0] for row in blocks['service_calls'].extra_tables[-1].rows] == ['N-1', 'N-2']
    assert [row[0] for row in blocks['work_orders'].extra_tables[-1].rows] == ['S-1']
    assert len(blocks['work_orders'].extra_tables) == 1


def test_partial_publication_refuses_unscoped_review_rows(tmp_path, monkeypatch):
    draft, _, bundle, _, _ = prepared(tmp_path, monkeypatch)
    group = bundle['groups'][0]
    review = flow.restored_group(bundle, group)
    target = next(row for row in review.rows if row.work_order == 'N-2')
    changes = {name: getattr(target, name) for name in flow.FIELDS}
    changes['site'] = ''
    changed = flow.change_row(bundle, 0, target.key, changes, excluded=False)
    changed_draft = flow.store_bundle(draft, changed, expected_revision=flow.revision(bundle))
    assert any(not row.site for row in preview(changed_draft, changed, 0).needs_review)
    with pytest.raises(ValueError, match='Resolve every candidate'):
        publish(changed_draft, changed, expected_revision=flow.revision(changed),
            expected_blocks=expected_blocks(changed_draft), index=0, confirmed=True, partial_confirmed=True)


def test_partial_publication_never_exports_held_financial_text(tmp_path, monkeypatch):
    draft, _, bundle, _, _ = prepared(tmp_path, monkeypatch)
    row = next(row for row in preview(draft, bundle, 0).candidates if row.work_order == 'N-2')
    changed = correct(draft, bundle, index=0, row_key=row.key,
        changes={'area': row.area, 'task': 'Invoice $123.45', 'tag': row.tag, 'performer': 'Unknown'})
    draft = flow.store_bundle(draft, changed, expected_revision=flow.revision(bundle))
    partial = publish(draft, changed, expected_revision=flow.revision(changed),
        expected_blocks=expected_blocks(draft), index=0, confirmed=True, partial_confirmed=True)
    assert all('$123.45' not in cell for block in partial.blocks for table in block.extra_tables
               for values in table.rows for cell in values)
    row = next(row for row in preview(draft, changed, 0).candidates if row.work_order == 'S-1')
    both = correct(draft, changed, index=0, row_key=row.key,
        changes={'area': row.area, 'task': 'Invoice $900.00', 'tag': row.tag, 'performer': 'Vendor/leased'})
    draft = flow.store_bundle(draft, both, expected_revision=flow.revision(changed))
    with pytest.raises(ValueError, match='Resolve every candidate'):
        publish(draft, both, expected_revision=flow.revision(both), expected_blocks=expected_blocks(draft),
                index=0, confirmed=True, partial_confirmed=True)


def test_partial_notice_rejects_price_bearing_facility_name(tmp_path, monkeypatch):
    draft, content, _, _, _ = prepared(tmp_path, monkeypatch)
    north, south = draft.profile.facilities
    profile = replace(draft.profile, facilities=(replace(north, title='Synthetic North $500'), south))
    draft = replace(draft, profile=profile, source_row_reviews=())
    bundle = flow.prepare_bundle(draft, content)
    draft = flow.store_bundle(draft, bundle)
    row = next(row for row in flow.restored_group(bundle, bundle['groups'][0]).rows if row.work_order == 'N-1')
    changed = correct(draft, bundle, index=0, row_key=row.key,
        changes={'area': 'Plant', 'task': 'Inspect pump', 'tag': 'P-1', 'performer': 'Unknown'})
    draft = flow.store_bundle(draft, changed, expected_revision=flow.revision(bundle))
    with pytest.raises(ValueError, match='price-free facility name'):
        publish(draft, changed, expected_revision=flow.revision(changed), expected_blocks=expected_blocks(draft),
                index=0, confirmed=True, partial_confirmed=True)


def test_partial_status_cannot_be_omitted_while_maintenance_remains(tmp_path, monkeypatch):
    draft, _, bundle, _, _ = prepared(tmp_path, monkeypatch)
    classified = classify_unknown(draft, bundle, index=0, site='north', performer='ENFRA onsite', confirmed=True)
    draft = flow.store_bundle(draft, classified, expected_revision=flow.revision(bundle))
    south = next(row for row in preview(draft, classified, 0).candidates if row.work_order == 'S-1')
    changed = correct(draft, classified, index=0, row_key=south.key,
        changes={'area': south.area, 'task': south.task, 'tag': south.tag, 'performer': 'Unknown'})
    draft = flow.store_bundle(draft, changed, expected_revision=flow.revision(classified))
    partial = publish(draft, changed, expected_revision=flow.revision(changed),
        expected_blocks=expected_blocks(draft), index=0, confirmed=True, partial_confirmed=True)
    assert check_binding(partial) is None
    assert next(b for b in partial.blocks if b.key == 'service_calls').extra_tables[-1].rows[0][0] == 'N-1'
    for hidden in (
        replace(partial, omitted_sections=('activity',)),
        replace(partial, profile=replace(partial.profile, excluded_sections=('activity',))),
        replace(partial, sections=tuple(replace(section, included=False) if section.key == 'activity' else section
                                        for section in partial.sections)),
        replace(partial, blocks=tuple(replace(b, source='Omit') if b.key == 'work_orders' else b
                                      for b in partial.blocks)),
    ):
        assert 'status for held sites is omitted' in check_binding(hidden)
        from app.monthly_report_checks import preflight
        assert any(item.code == 'maintenance_source' and item.blocking for item in preflight(hidden))


def test_partial_publish_refuses_omitted_activity_status(tmp_path, monkeypatch):
    draft, _, bundle, _, _ = prepared(tmp_path, monkeypatch)
    for hidden in (
        replace(draft, omitted_sections=('activity',)),
        replace(draft, profile=replace(draft.profile, excluded_sections=('activity',))),
        replace(draft, sections=tuple(replace(section, included=False) if section.key == 'activity' else section
                                      for section in draft.sections)),
        replace(draft, blocks=tuple(replace(b, source='Omit') if b.key == 'work_orders' else b
                                    for b in draft.blocks)),
    ):
        with pytest.raises(ValueError, match='Include the destination section'):
            publish(hidden, bundle, expected_revision=flow.revision(bundle),
                expected_blocks=expected_blocks(hidden), index=0, confirmed=True, partial_confirmed=True)


def test_partial_confirmation_on_source_workspace_is_explicit(tmp_path, monkeypatch):
    draft, content, _, _, _ = prepared(tmp_path, monkeypatch)
    script = """
import streamlit as st
from app.monthly_report_work_order_review_ui import render_reviewed_rows
draft = st.session_state['draft']
draft, blocks = render_reviewed_rows(draft, {b.key:b for b in draft.blocks}, 'partial-ui', st.session_state['content'])
st.session_state['draft'] = draft
"""
    app = AppTest.from_string(script, default_timeout=20)
    app.session_state['draft'] = draft
    app.session_state['content'] = content
    app.run()
    next(w for w in app.checkbox if w.label == 'Review this file for Maintenance').check().run()
    assert any('Example North' in info.value and 'held until reviewed' in info.value for info in app.info)
    next(w for w in app.checkbox if w.label.startswith('I reviewed the completed non-PM rows')).check()
    next(w for w in app.checkbox if w.label.startswith('Include only sites without unresolved rows in this table')).check()
    next(w for w in app.button if w.label == 'Include reviewed Maintenance and vendor work').click().run()
    assert not app.exception
    result = app.session_state['draft']
    assert check_binding(result) is None
    tables = next(b for b in result.blocks if b.key == 'work_orders').extra_tables
    assert tables[0].rows[0][0] == 'S-1'
    assert tables[-1].rows[0][0] == 'Example North'


def test_partial_status_and_only_eligible_work_in_actual_docx(tmp_path, monkeypatch):
    from io import BytesIO
    from docx import Document
    from app.monthly_report_docx import _build_verified_docx

    draft, _, bundle, _, _ = prepared(tmp_path, monkeypatch)
    partial = publish(draft, bundle, expected_revision=flow.revision(bundle),
        expected_blocks=expected_blocks(draft), index=0, confirmed=True, partial_confirmed=True)
    document = Document(BytesIO(_build_verified_docx(partial)))
    text = '\n'.join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
    assert 'Rows from this work-order source table are withheld pending review.' in text
    assert 'Example North' in text and 'S-1' in text
    assert 'N-1' not in text and 'N-2' not in text
