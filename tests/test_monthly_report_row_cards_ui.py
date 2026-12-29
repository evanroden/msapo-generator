"""Proposal/onsite cards expose every source field through one native editor."""
from dataclasses import replace
from datetime import date
from io import BytesIO

from docx import Document
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_active_work as active
from app.monthly_report_docx import assemble_docx
from app.monthly_report_model import BlockSpec, ColumnSpec, ReportTable, ResolvedBlock, default_sections


SCRIPT = '''
from dataclasses import replace
from types import SimpleNamespace
import streamlit as st
from app.monthly_report_guided import _edit_content
from app.monthly_report_model import BlockSpec, ColumnSpec, ReportPeriod, ReportTable, ResolvedBlock, synthetic_draft, synthetic_profiles
from app.monthly_report_ui import _field
draft = st.session_state.setdefault('draft', synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9)))
block = st.session_state.setdefault('block', INITIAL)
spec = SPEC
changed = _edit_content(spec, block, SimpleNamespace(profile=draft.profile), 'row_test', {}, _field, draft)
st.session_state['result'] = changed
if st.session_state.get('commit', True):
    st.session_state['block'] = changed
'''


PROPOSAL_COLUMNS = ('Proposal #', 'Facility', 'Vendor', 'Work Description', 'Status', 'Decision', 'Technical Notes')
PROPOSAL_ROWS = (('0007', 'North', 'Synthetic vendor', 'Long proposal scope ' * 12, 'On hold', 'Awaiting review', 'Keep 45 gpm'),
                 ('0008', 'South', 'Other vendor', 'Long proposal scope ' * 12, 'Declined', 'Alternative requested', 'Keep second source note'))


def example(key='proposals', rows=None, *, extra=False):
    if key == 'proposals':
        spec = BlockSpec(key, 'table', columns=tuple(ColumnSpec(str(n), title) for n, title in enumerate(PROPOSAL_COLUMNS)))
        rows = PROPOSAL_ROWS if rows is None else rows
    else:
        spec = next(spec for section in default_sections() for spec in section.blocks if spec.key == key)
        rows = (('00042', '2026-09-12', 'North plant', 'Inspect pump\nRetain the second line', 'P-0007'),) if rows is None else rows
    block = ResolvedBlock(key, 'This month', rows=rows, references=('synthetic-owned-source',))
    if extra:
        block = replace(block, rows=(), extra_tables=(ReportTable(tuple(column.title for column in spec.columns), rows, 'native-table-origin'),))
    return spec, block


def workspace(key='proposals', rows=None, *, extra=False):
    spec, block = example(key, rows, extra=extra)
    return AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()


def button(app, label, index=0):
    return [item for item in app.button if item.label == label][index]


def field(app, title, kind='text_input'):
    return next(item for item in getattr(app, kind) if item.label == title)


def test_proposal_summary_exposes_identifiers_status_and_decision_without_a_grid():
    app = workspace()
    assert not app.exception and not app.dataframe
    captions = '\n'.join(item.value for item in app.caption)
    assert all(value in captions for value in ('0007', 'North', 'Synthetic vendor', 'Status: On hold', 'Decision: Awaiting review'))
    button(app, 'Edit proposal').click().run()
    assert not app.exception and not app.dataframe
    labels = {item.label for kind in ('text_input', 'text_area') for item in getattr(app, kind)}
    assert labels == set(PROPOSAL_COLUMNS)
    assert field(app, 'Status').value == 'On hold'
    assert field(app, 'Decision').value == 'Awaiting review'
    assert field(app, 'Work Description', 'text_area').value == PROPOSAL_ROWS[0][3]


def test_closing_a_row_saved_before_its_table_had_more_columns_changes_nothing():
    """A saved capital row has three cells; its table now shows Date and Source too."""
    rows = (('North', '1', 'Renew the synthetic pump'), ('South', '2', 'Renew the synthetic valve'))
    app = workspace('capital_renewal', rows)
    before = app.session_state['block'] = replace(app.session_state['block'], reviewed_fingerprint='reviewed')
    app.run()
    button(app, 'Edit capital item').click().run()
    assert field(app, 'Date').value == field(app, 'Source').value == ''
    button(app, 'Close editing').click().run()
    assert not app.exception and not app.text_input
    assert app.session_state['block'] == before  # Also its review.
    button(app, 'Edit capital item').click().run()
    field(app, 'Source').set_value('Synthetic inspection note')
    button(app, 'Close editing').click().run()
    changed = app.session_state['block']
    assert changed.rows == ((*rows[0], '', 'Synthetic inspection note'), rows[1])
    assert not changed.reviewed_fingerprint


def test_same_event_edit_then_close_reopen_keeps_committed_value_and_exact_other_row():
    app = workspace()
    before = app.session_state['block']
    button(app, 'Edit proposal').click().run()
    identity = field(app, 'Decision').proto.id
    field(app, 'Decision').set_value('Approved subject to the named condition.')
    button(app, 'Close editing').click().run()
    assert not app.exception and not app.text_input
    result = app.session_state['block']
    assert result.rows[0][5] == 'Approved subject to the named condition.'
    assert result.rows[1] == before.rows[1] and result.references == before.references
    button(app, 'Edit proposal').click().run()
    assert field(app, 'Decision').value == result.rows[0][5]
    # Each editor session mounts fresh field keys (as contact editors do) so
    # a cancelled session's mirrored text cannot resurface; identity is
    # stable within the reopened session instead.
    reopened_identity = field(app, 'Decision').proto.id
    assert reopened_identity != identity
    field(app, 'Status').set_value('Owner-specific status remains literal').run()
    assert field(app, 'Decision').proto.id == reopened_identity
    assert app.session_state['block'].rows[0][4] == 'Owner-specific status remains literal'


def test_clicking_other_same_title_row_captures_pending_text_without_changing_row_identity():
    app = workspace()
    button(app, 'Edit proposal').click().run()
    field(app, 'Technical Notes', 'text_area').set_value('First row note delivered with other Edit.')
    button(app, 'Edit proposal').click().run()  # Only the second row offers Edit while the first is open.
    assert not app.exception
    assert app.session_state['block'].rows[0][-1] == 'First row note delivered with other Edit.'
    assert field(app, 'Proposal #').value == '0008'
    field(app, 'Decision').set_value('Second row decision').run()
    assert app.session_state['block'].rows[1][5] == 'Second row decision'
    assert app.session_state['block'].rows[0][5] == PROPOSAL_ROWS[0][5]


def test_remove_another_row_captures_open_native_edit_and_keeps_correct_source_row():
    app = workspace()
    button(app, 'Edit proposal').click().run()
    field(app, 'Technical Notes', 'text_area').set_value('Retain this edit when removing another row.')
    button(app, 'Remove proposal', 1).click().run()
    assert not app.exception
    assert len(app.session_state['block'].rows) == 1
    assert app.session_state['block'].rows[0][0] == '0007'
    assert app.session_state['block'].rows[0][-1] == 'Retain this edit when removing another row.'
    assert field(app, 'Proposal #').value == '0007'


def test_onsite_native_date_and_identifiers_remain_reachable_and_preserve_unknown_blanks():
    app = workspace('service_calls')
    assert not app.exception and not app.dataframe
    button(app, 'Edit onsite call').click().run()
    assert field(app, 'WO #').value == '00042'
    assert field(app, 'Tag #').value == 'P-0007'
    assert field(app, 'Finish Date', 'date_input').value == date(2026, 9, 12)
    field(app, 'Task Code-Description', 'text_area').set_value('Inspected pump; follow-up remains open.')
    field(app, 'Finish Date', 'date_input').set_value(None)
    button(app, 'Close editing').click().run()
    assert not app.exception
    assert app.session_state['block'].rows == (('00042', '', 'North plant', 'Inspected pump; follow-up remains open.', 'P-0007'),)


def test_recorded_unknown_onsite_date_stays_literal_and_its_native_input_does_not_change_type():
    rows = (('00042', 'Unknown', 'North plant', 'Inspect pump', 'P-0007'),)
    app = workspace('service_calls', rows)
    button(app, 'Edit onsite call').click().run()
    date_field = field(app, 'Finish Date')
    identity = date_field.proto.id
    assert date_field.value == 'Unknown'
    date_field.set_value('2026-09-12').run()
    assert not app.exception
    assert field(app, 'Finish Date').proto.id == identity
    assert app.session_state['block'].rows[0][1] == '2026-09-12'


def test_clearing_and_reentering_all_fields_retains_row_slot_native_identity_and_other_row():
    app = workspace()
    button(app, 'Edit proposal').click().run()
    identity = field(app, 'Proposal #').proto.id
    for kind in ('text_input', 'text_area'):
        for item in getattr(app, kind):
            item.set_value('')
    app.run()
    assert not app.exception and app.session_state['block'].rows == (PROPOSAL_ROWS[1],)
    assert field(app, 'Proposal #').proto.id == identity
    field(app, 'Proposal #').set_value('0009').run()
    assert field(app, 'Proposal #').proto.id == identity
    assert app.session_state['block'].rows[0][0] == '0009'
    assert app.session_state['block'].rows[1] == PROPOSAL_ROWS[1]


def test_ambiguous_imported_headings_are_corrected_before_row_entry_without_replaying_prices():
    spec, block = example(extra=True)
    table = ReportTable(('Work Description Cost Recommendation', 'Column 2', 'Column 3'),
                        (('Replace pump', '$500', 'Awaiting a decision'),), 'native-table-origin')
    block = replace(block, extra_tables=(table,))
    app = AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()
    assert not app.exception and not any(item.label == 'Edit proposal' for item in app.button)
    for item, title in zip(app.text_input, ('Work Description', 'Cost', 'Decision')):
        item.set_value(title)
    app.run()
    button(app, 'Use these column names').click().run()
    app.run()
    assert not app.exception
    corrected = app.session_state['block'].extra_tables[0]
    assert corrected.columns == ('Work Description', 'Decision')
    assert corrected.rows == (('Replace pump', 'Awaiting a decision'),)
    assert corrected.reference == table.reference
    button(app, 'Edit proposal').click().run()
    field(app, 'Decision').set_value('Approved scope').run()
    assert app.session_state['block'].extra_tables[0].rows == (('Replace pump', 'Approved scope'),)


def test_duplicate_source_headings_remain_distinct_in_native_edit_and_conflict_comparison():
    spec, block = example(extra=True)
    table = ReportTable(('Proposal #', 'Decision', 'Decision'), (('0007', 'Client', 'Internal'),), 'native-table-origin')
    block = replace(block, extra_tables=(table,))
    app = AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()
    button(app, 'Edit proposal').click().run()
    decisions = [item for item in app.text_input if item.label == 'Decision']
    decisions[1].set_value('Pending internal revision')
    incoming = replace(table, rows=(('0009', 'New client', 'New internal'),))
    app.session_state['block'] = replace(block, extra_tables=(incoming,))
    app.run()
    assert not app.exception
    assert tuple(app.dataframe[1].value.columns) == ('Proposal #', '2. Decision', '3. Decision')
    assert tuple(app.dataframe[1].value.iloc[0]) == ('0007', 'Client', 'Pending internal revision')
    button(app, 'Use row edits').click().run()
    result = app.session_state['block'].extra_tables[0]
    assert result.columns == table.columns and result.reference == table.reference
    assert result.rows == (('0007', 'Client', 'Pending internal revision'),)


def test_correcting_another_imported_table_keeps_open_row_identity_and_delivered_text():
    spec, block = example(extra=True)
    ambiguous = ReportTable(('Work Description Cost Recommendation', 'Column 2', 'Column 3'),
                            (('Replace pump', '$500', 'Awaiting a decision'),), 'second-origin')
    block = replace(block, extra_tables=(*block.extra_tables, ambiguous))
    app = AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()
    button(app, 'Edit proposal').click().run()
    identity = field(app, 'Decision').proto.id
    for item, title in zip([item for item in app.text_input if item.label.endswith(' heading')],
                           ('Work Description', 'Cost', 'Decision')):
        item.set_value(title)
    app.run()
    field(app, 'Decision').set_value('Delivered with other table correction')
    button(app, 'Use these column names').click().run()
    app.run()
    assert not app.exception and field(app, 'Decision').proto.id == identity
    assert app.session_state['block'].extra_tables[0].rows[0][5] == 'Delivered with other table correction'
    assert app.session_state['block'].extra_tables[1].columns == ('Work Description', 'Decision')


@pytest.mark.parametrize('key,label', [('proposals', 'proposal'), ('service_calls', 'onsite call')])
def test_add_blank_close_and_remove_do_not_create_phantom_rows(key, label):
    app = workspace(key, ())
    original = app.session_state['block']
    button(app, 'Add ' + label).click().run()
    assert not app.exception and app.session_state['block'] == original
    button(app, 'Close editing').click().run()
    assert app.session_state['block'] == original
    button(app, 'Add ' + label).click().run()
    app.text_input[0].set_value('0009').run()
    assert len(app.session_state['block'].rows) == 1
    button(app, 'Close editing').click().run()
    stale_remove = button(app, 'Remove ' + label)
    stale_remove.click().run()
    assert not app.exception and not app.session_state['block'].rows
    stale_remove.click().run()
    assert not app.exception and not app.session_state['block'].rows


def test_consecutive_row_edits_before_parent_commit_keep_the_whole_delivered_row():
    app = workspace()
    button(app, 'Edit proposal').click().run()
    original = app.session_state['block']
    app.session_state['commit'] = False
    field(app, 'Status').set_value('Approved').run()
    field(app, 'Decision').set_value('Proceed with scope only').run()
    assert app.session_state['block'] == original
    assert app.session_state['result'].rows[0][4:6] == ('Approved', 'Proceed with scope only')
    app.session_state['commit'] = True
    button(app, 'Close editing').click().run()
    assert app.session_state['block'].rows[0][4:6] == ('Approved', 'Proceed with scope only')


@pytest.mark.parametrize('extra', [False, True])
@pytest.mark.parametrize('key,noun,prose', [
    ('rfi_matrix', 'request', 'Requested item'),
    ('proposals', 'proposal', 'Work Description'),
    ('service_calls', 'onsite call', 'Task Code-Description'),
])
def test_new_row_blur_and_close_before_parent_commit_keep_the_original_baseline(key, noun, prose, extra):
    app = workspace(key, (), extra=extra)
    original = app.session_state['block']
    button(app, 'Add ' + noun).click().run()
    # A native field can render its acknowledged value before the parent
    # report has committed it. The next blur and Close arrive together.
    app.session_state['commit'] = False
    identifier = app.text_input[0]
    identifier.set_value('SYNTHETIC-001').run()
    assert app.session_state['block'] == original
    identity = field(app, prose, 'text_area').proto.id
    field(app, prose, 'text_area').set_value('Synthetic complete request or work scope.')
    button(app, 'Close editing').click().run()
    assert not app.exception and not app.warning and not app.dataframe
    assert not app.text_input and not app.text_area
    result = app.session_state['result']
    rows = result.extra_tables[0].rows if extra else result.rows
    assert len(rows) == 1 and rows[0][0] == 'SYNTHETIC-001'
    assert 'Synthetic complete request or work scope.' in rows[0]
    assert app.session_state['block'] == original
    app.session_state['commit'] = True
    app.run()
    assert app.session_state['block'] == result
    button(app, 'Edit ' + noun).click().run()
    # The reopened session mounts fresh field keys; the committed text is
    # what must survive, seeded from the draft row.
    assert field(app, prose, 'text_area').proto.id != identity
    assert field(app, prose, 'text_area').value == 'Synthetic complete request or work scope.'
    assert result.references == original.references
    if extra:
        assert result.extra_tables[0].reference == original.extra_tables[0].reference
        assert result.extra_tables[0].columns == original.extra_tables[0].columns


@pytest.mark.parametrize('extra', [False, True])
def test_new_request_blur_and_close_still_conflict_with_an_unrelated_current_table(extra):
    app = workspace('rfi_matrix', (), extra=extra)
    original = app.session_state['block']
    button(app, 'Add request').click().run()
    app.session_state['commit'] = False
    field(app, 'Facility').set_value('Synthetic North').run()
    unrelated = (('Other site', 'An independently entered request.', 'Unknown'),)
    changed = (replace(original, extra_tables=(replace(original.extra_tables[0], rows=unrelated),))
               if extra else replace(original, rows=unrelated))
    app.session_state['block'] = changed
    app.session_state['commit'] = True
    field(app, 'Requested item', 'text_area').set_value('The pending request remains recoverable.')
    button(app, 'Close editing').click().run()
    assert not app.exception and app.session_state['block'] == changed
    assert any('Both versions are kept' in item.value for item in app.warning)
    assert app.dataframe[1].value.iloc[0]['Requested item'] == 'The pending request remains recoverable.'
    button(app, 'Keep current table').click().run()
    assert app.session_state['block'] == changed


def test_changed_canonical_table_keeps_both_versions_until_explicit_version_bound_choice():
    app = workspace()
    button(app, 'Edit proposal').click().run()
    field(app, 'Decision').set_value('Pending human edit.')
    original = app.session_state['block']
    changed = replace(original, rows=(('0099', *original.rows[0][1:]), original.rows[1]))
    app.session_state['block'] = changed
    app.run()
    assert not app.exception and app.session_state['block'] == changed
    assert any('Both versions are kept' in item.value for item in app.warning)
    assert len(app.dataframe) == 2
    assert app.dataframe[1].value.iloc[0]['Decision'] == 'Pending human edit.'
    button(app, 'Keep current table').click().run()
    assert not app.exception and app.session_state['block'] == changed


@pytest.mark.parametrize('boundary', ['report', 'source'])
def test_old_native_action_cannot_edit_replaced_report_or_source(boundary):
    app = workspace()
    button(app, 'Edit proposal').click().run()
    old_close = button(app, 'Close editing')
    field(app, 'Decision').set_value('Earlier source or report only.')
    original = app.session_state['block']
    incoming = replace(original, rows=(('0099', *original.rows[0][1:]),))
    if boundary == 'report':
        app.session_state['row_test_rich_text_epoch'] = 'new-report-incarnation'
    else:
        incoming = replace(incoming, references=('replacement-source',))
    app.session_state['block'] = incoming
    old_close.click().run()
    assert not app.exception and app.session_state['block'] == incoming
    assert not app.text_input and not app.text_area
    button(app, 'Edit proposal').click().run()
    assert field(app, 'Proposal #').value == '0099'
    assert field(app, 'Decision').value == PROPOSAL_ROWS[0][5]


@pytest.mark.parametrize('extra', [False, True])
def test_schema_provenance_durable_rows_and_actual_word_output_remain_editable(monkeypatch, tmp_path, extra):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    app = workspace(extra=extra)
    original = app.session_state['block']
    button(app, 'Edit proposal').click().run()
    field(app, 'Decision').set_value('Conditional approval: retain source scope').run()
    block = app.session_state['block']
    assert block.references == original.references
    if extra:
        assert block.extra_tables[0].reference == original.extra_tables[0].reference
        assert block.extra_tables[0].columns == PROPOSAL_COLUMNS
    spec, _ = example()
    draft = app.session_state['draft']
    section = next(section for section in default_sections() if section.key == 'proposals')
    draft = replace(draft, sections=(replace(section, blocks=(spec,)),), blocks=(block,))
    # The synthetic source identifier is retained for correction. This test
    # supplies no actual source object and asserts output under the existing
    # nonblocking historical-reference qualification only.
    from app.monthly_report_checks import preflight
    assert not any(check.blocking for check in preflight(draft))
    kept = active.save('f' * 32, draft, expected_revision=0, base_snapshot_revision=0)
    loaded = active.load('f' * 32, draft.profile.contract, draft.profile.key, draft.period)
    assert loaded.draft == draft and kept.revision == loaded.revision
    word = assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint)
    (tmp_path / 'row-cards.docx').write_bytes(word)
    document = Document(BytesIO(word))
    native = next(table for table in document.tables if 'Proposal #' in [cell.text for cell in table.rows[0].cells])
    assert tuple(cell.text for cell in native.rows[0].cells) == PROPOSAL_COLUMNS
    assert tuple(cell.text for cell in native.rows[1].cells)[0] == '0007'
    assert tuple(cell.text for cell in native.rows[1].cells)[5] == 'Conditional approval: retain source scope'
    assert tuple(cell.text for cell in native.rows[2].cells) == PROPOSAL_ROWS[1]


@pytest.mark.parametrize('key,noun,rows', [
    ('capital_renewal', 'capital item', (('North', 'Pump', 'Inspect vibration'), ('South', 'Fan', 'Replace bearing'))),
    ('end_of_life', 'replacement item', (('North', 'Pump', '2028'), ('South', 'Fan', '2030'))),
])
def test_capital_and_replacement_cards_keep_rows_through_edit_remove_undo(key, noun, rows):
    app = workspace(key, rows)
    assert not app.exception and not app.dataframe
    button(app, 'Edit ' + noun, 1).click().run()
    # Edit a sibling after removing the first row; Undo must not restore an old table.
    button(app, 'Remove ' + noun, 0).click().run()
    labels = [x.label for x in app.text_input]
    assert labels
    target = next(item for item in app.text_area if item.label == 'Recommendation') if key == 'capital_renewal' else app.text_input[-1]
    target.set_value('Later correction').run()
    button(app, 'Undo last removal').click().run()
    assert not app.exception
    result = app.session_state['result']
    assert result.rows[0] == rows[0]
    assert result.rows[1][2] == 'Later correction'


def test_row_removal_undo_refuses_changed_external_identity():
    app = workspace()
    button(app, 'Remove proposal', 0).click().run()
    app.run()  # Acknowledge removal before an independent external edit.
    app.session_state['block'] = replace(app.session_state['block'], rows=(PROPOSAL_ROWS[1], PROPOSAL_ROWS[0]))
    app.run()
    before = app.session_state['block']
    button(app, 'Undo last removal').click().run()
    assert app.session_state['result'].rows == before.rows
    assert any('table changed since removal' in item.value for item in app.warning)


def test_last_primary_row_can_be_restored_alongside_imported_table():
    spec, block = example('capital_renewal', (('North', 'High', 'Inspect pump'),))
    block = replace(block, extra_tables=(ReportTable(('Notes',), (('Keep imported detail',),)),))
    app = AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()
    button(app, 'Remove capital item', 1).click().run()
    app.run()
    assert app.session_state['result'].rows == ()
    button(app, 'Undo last removal').click().run()
    assert app.session_state['result'].rows == block.rows
    assert app.session_state['result'].extra_tables == block.extra_tables


def test_replacement_timing_retains_free_text_for_legacy_date_schema():
    spec, block = example('end_of_life', (('North', 'Pump', '2028-01-01'),))
    spec = replace(spec, columns=(*spec.columns[:-1], replace(spec.columns[-1], type='date')))
    app = AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()
    button(app, 'Edit replacement item').click().run()
    field(app, 'Expected replacement timing').set_value('2029').run()
    assert app.session_state['result'].rows[0][-1] == '2029'


def test_cleared_primary_row_stays_editable_alongside_imported_table():
    spec, block = example('end_of_life', (('North', 'Pump', '2028'),))
    block = replace(block, extra_tables=(ReportTable(('Notes',), (('Keep imported detail',),)),))
    app = AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()
    button(app, 'Edit replacement item', 1).click().run()
    for widget in app.text_input:
        widget.set_value('')
    app.run()
    app.run()
    app.run()
    assert app.session_state['result'].rows == ()
    field(app, 'Expected replacement timing').set_value('2029').run()
    assert app.session_state['result'].rows == (('', '', '2029'),)
    assert app.session_state['result'].extra_tables == block.extra_tables


@pytest.mark.parametrize('key,noun', [
    ('capital_renewal', 'capital item'),
    ('end_of_life', 'replacement item'),
])
def test_imported_only_capital_and_replacement_tables_use_native_cards(key, noun):
    spec, block = example(key, ())
    table = ReportTable(('Notes', 'Notes', ''),
                        (('Original first', 'Distinct second', 'Unlabeled third'),),
                        'synthetic-imported-source')
    block = replace(block, extra_tables=(table,))
    app = AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()
    assert not app.exception and not app.dataframe
    button(app, 'Edit ' + noun).click().run()
    assert len([widget for widget in app.text_area if widget.label == 'Notes']) == 2
    assert field(app, 'Column 3').value == 'Unlabeled third'
    field(app, 'Column 3').set_value('Exact changed third')
    button(app, 'Close editing').click().run()
    result = app.session_state['block']
    assert result.rows == ()
    assert result.extra_tables[0].rows == (('Original first', 'Distinct second', 'Exact changed third'),)
    assert result.extra_tables[0].columns == table.columns
    assert result.extra_tables[0].reference == table.reference
    assert result.references == block.references
    app.run()
    assert not app.exception and not app.dataframe
    button(app, 'Edit ' + noun).click().run()
    assert field(app, 'Column 3').value == 'Exact changed third'


@pytest.mark.parametrize('key,noun', [
    ('capital_renewal', 'capital item'),
    ('end_of_life', 'replacement item'),
])
def test_mixed_primary_clear_then_imported_card_edit_survives_rerender(key, noun):
    spec, block = example(key, (('North', 'Pump', '2028'),))
    table = ReportTable(('Notes', 'Notes', ''),
                        (('First original', 'Second original', 'Unlabeled original'),),
                        'synthetic-imported-source')
    block = replace(block, extra_tables=(table,))
    app = AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()
    # Clear the final primary row without closing the editor. That blank
    # native draft is not content and must not make another table fall back.
    button(app, 'Edit ' + noun, 1).click().run()
    for widget in (*app.text_input, *app.text_area):
        widget.set_value('')
    app.run()
    app.run()
    app.run()
    assert app.session_state['block'].rows == ()
    button(app, 'Edit ' + noun).click().run()
    app.run()  # A second rerun must not turn imported native fields into a grid.
    assert not app.exception and not app.dataframe
    duplicate_fields = [widget for widget in app.text_area if widget.label == 'Notes']
    assert len(duplicate_fields) == 2
    duplicate_fields[1].set_value('Second changed without blur')
    button(app, 'Close editing').click().run()
    result = app.session_state['block']
    assert result.rows == ()
    assert result.extra_tables[0].rows == (('First original', 'Second changed without blur', 'Unlabeled original'),)
    assert result.extra_tables[0].columns == table.columns
    assert result.extra_tables[0].reference == table.reference
    assert result.references == block.references
    app.run()
    assert not app.exception and not app.dataframe
    button(app, 'Edit ' + noun).click().run()
    assert [widget.value for widget in app.text_area if widget.label == 'Notes'][1] == 'Second changed without blur'


def test_last_onsite_primary_remove_undo_stays_available_with_imported_table():
    spec, block = example('service_calls')
    note = ReportTable(('Notes',), (('Keep imported onsite context',),),
                       'synthetic-onsite-import-reference')
    block = replace(block, extra_tables=(note,))
    app = AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()
    assert not app.exception and not app.dataframe
    button(app, 'Remove onsite call').click().run()
    app.run()  # Acknowledge the empty primary table before the Undo action.
    assert app.session_state['block'].rows == ()
    assert app.session_state['block'].extra_tables == (note,)
    button(app, 'Undo last removal').click().run()
    result = app.session_state['block']
    assert not app.exception and not app.dataframe
    assert result.rows == block.rows
    assert result.extra_tables == block.extra_tables
    assert result.references == block.references
    button(app, 'Edit onsite call').click().run()
    assert field(app, 'Finish Date', 'date_input').value == date(2026, 9, 12)


@pytest.mark.parametrize('key,rows,expected', [
    ('capital_renewal', (('North', 'P1', 'Replace pump'),), 'Priority: P1'),
    ('end_of_life', (('North', 'Pump', '2028'),), 'Expected replacement timing: 2028'),
    ('end_of_life', (('South', 'Fan', ''),), 'Expected replacement timing: Not recorded'),
])
def test_collapsed_capital_cards_expose_priority_and_replacement_schedule(key, rows, expected):
    app = workspace(key, rows)
    assert not app.exception and not app.dataframe
    assert not app.text_input and not app.text_area  # No row editor must be opened.
    captions = '\n'.join(item.value for item in app.caption)
    assert expected in captions
    assert app.session_state['block'].rows == rows


def test_duplicate_imported_priority_columns_have_distinct_literal_summary_values():
    spec, block = example('capital_renewal', ())
    imported = ReportTable(('Priority', 'Priority', ''),
                           (('P1', 'P2', 'Keep third physical cell'),),
                           'synthetic-priority-reference')
    block = replace(block, extra_tables=(imported,))
    app = AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()
    assert not app.exception and not app.dataframe
    captions = '\n'.join(item.value for item in app.caption)
    assert 'Priority: P1' in captions and 'Priority: P2' in captions
    assert app.session_state['block'].extra_tables == (imported,)


@pytest.mark.parametrize('external_change', [False, True])
def test_rapid_stale_snapshot_clears_accept_only_their_own_intermediate_row(monkeypatch, external_change):
    from app import monthly_report_row_cards_ui as cards
    import streamlit as st
    spec, block = example('capital_renewal', (('North', 'High', 'Inspect pump'),))
    app = AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()
    button(app, 'Edit capital item').click().run()
    state = dict(app.session_state.filtered_state)
    key = next(k for k, value in state.items() if isinstance(value, dict) and value.get('group_args'))
    expected, tokens, active_token, fields = state[key]['group_args']
    # Model three blur callbacks delivered from one rendered snapshot while
    # the parent report has committed only the first field's own transition.
    with monkeypatch.context() as patch:
        patch.setattr(st, 'session_state', state)
        for field_key, *_ in fields:
            state[field_key] = ''
            cards._queue(key, expected, tokens, active_token, fields, group=(key,))
            if field_key == fields[0][0]:
                intermediate = state[key]['pending']['result']
    app.session_state[key] = state[key]
    app.session_state['block'] = replace(block, rows=(('Independent', 'High', 'Inspect pump'),)
                                        if external_change else intermediate)
    app.run()
    assert not app.exception
    if external_change:
        assert any('Both versions are kept' in item.value for item in app.warning)
        assert app.session_state['block'].rows[0][0] == 'Independent'
    else:
        assert not app.warning and not app.dataframe
        assert app.session_state['block'].rows == ()

@pytest.mark.parametrize('external_change', [False, True])
def test_acknowledged_first_blur_retains_exact_stale_snapshot_lineage(monkeypatch, external_change):
    from app import monthly_report_row_cards_ui as cards
    import streamlit as st
    spec, block = example('capital_renewal', (('North', 'High', 'Inspect pump'),))
    app = AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()
    button(app, 'Edit capital item').click().run()
    state = dict(app.session_state.filtered_state)
    key = next(k for k, value in state.items() if isinstance(value, dict) and value.get('group_args'))
    expected, tokens, active_token, fields = state[key]['group_args']
    with monkeypatch.context() as patch:
        patch.setattr(st, 'session_state', state)
        state[fields[0][0]] = ''
        cards._queue(key, expected, tokens, active_token, fields, group=(key,))
        acknowledged = state[key]['pending']['result']
    app.session_state[key] = state[key]
    app.session_state[fields[0][0]] = ''
    app.session_state['block'] = replace(block, rows=acknowledged)
    app.run()
    assert not app.session_state[key].get('pending')  # First blur was acknowledged.
    state = dict(app.session_state.filtered_state)
    with monkeypatch.context() as patch:
        patch.setattr(st, 'session_state', state)
        for field_key, *_ in fields[1:]:
            state[field_key] = ''
            cards._queue(key, expected, tokens, active_token, fields, group=(key,))
    app.session_state[key] = state[key]
    app.session_state['block'] = replace(block, rows=(('Independent', 'High', 'Inspect pump'),)
                                        if external_change else acknowledged)
    app.run()
    assert not app.exception
    if external_change:
        assert any('Both versions are kept' in item.value for item in app.warning)
        assert app.session_state['block'].rows[0][0] == 'Independent'
    else:
        assert not app.warning and not app.dataframe
        assert app.session_state['block'].rows == ()


@pytest.mark.parametrize('external_change', [False, True])
def test_capital_mixed_render_blurs_keep_exact_pending_lineage(monkeypatch, external_change):
    """WebKit may deliver old, new, old snapshots while clearing three fields."""
    from app import monthly_report_row_cards_ui as cards
    import streamlit as st
    spec, block = example('capital_renewal', (('North', 'High', 'Inspect pump'),))
    app = AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()
    button(app, 'Edit capital item').click().run()
    state = dict(app.session_state.filtered_state)
    key = next(k for k, value in state.items()
               if isinstance(value, dict) and value.get('group_args'))
    original, tokens, active, fields = state[key]['group_args']

    with monkeypatch.context() as patch:
        patch.setattr(st, 'session_state', state)
        state[fields[0][0]] = ''
        cards._queue(key, original, tokens, active, fields, group=(key,))
        first = state[key]['pending']['result']
        assert first == (('', 'High', 'Inspect pump', '', ''),)
        state[fields[1][0]] = ''
        cards._queue(key, first, tokens, active, fields, group=(key,))
        assert state[key]['pending']['result'] == (('', '', 'Inspect pump', '', ''),)
        # Third blur can arrive with its original callback args even though
        # the second blur was rendered against the first acknowledged edit.
        state[fields[2][0]] = ''
        cards._queue(key, original, tokens, active, fields, group=(key,))
        assert state[key]['pending']['result'] == ()

    app.session_state[key] = state[key]
    changed = (replace(block, rows=(('Independent', 'High', 'Inspect pump'),))
               if external_change else replace(block, rows=first))
    app.session_state['block'] = changed
    app.run()
    assert not app.exception
    if external_change:
        assert app.session_state['block'] == changed
        assert any('Both versions are kept' in item.value for item in app.warning)
    else:
        assert not app.warning and not app.dataframe
        assert app.session_state['block'].rows == ()


@pytest.mark.parametrize('external_change', [False, True])
def test_mixed_old_and_new_blurs_preserve_only_own_acknowledged_rows(monkeypatch, external_change):
    from app import monthly_report_row_cards_ui as cards
    import streamlit as st
    spec, block = example('capital_renewal', (('North', 'High', 'Inspect pump'),))
    app = AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()
    button(app, 'Edit capital item').click().run()
    state = dict(app.session_state.filtered_state)
    key = next(k for k, value in state.items() if isinstance(value, dict) and value.get('group_args'))
    old_expected, tokens, active, old_fields = state[key]['group_args']
    with monkeypatch.context() as patch:
        patch.setattr(st, 'session_state', state)
        state[old_fields[0][0]] = ''
        cards._queue(key, old_expected, tokens, active, old_fields, group=(key,))
        acknowledged = state[key]['pending']['result']
    app.session_state[key] = state[key]
    app.session_state[old_fields[0][0]] = ''
    app.session_state['block'] = replace(block, rows=acknowledged)
    app.run()
    state = dict(app.session_state.filtered_state)
    fresh_expected, fresh_tokens, fresh_active, fresh_fields = state[key]['group_args']
    assert fresh_expected == acknowledged and fresh_tokens == tokens and fresh_active == active
    with monkeypatch.context() as patch:
        patch.setattr(st, 'session_state', state)
        state[fresh_fields[1][0]] = ''
        cards._queue(key, fresh_expected, tokens, active, fresh_fields, group=(key,))
        state[old_fields[2][0]] = ''
        cards._queue(key, old_expected, tokens, active, old_fields, group=(key,))
    app.session_state[key] = state[key]
    app.session_state['block'] = replace(block, rows=(('Independent', 'High', 'Inspect pump'),)
                                        if external_change else acknowledged)
    app.run()
    assert not app.exception
    if external_change:
        assert any('Both versions are kept' in item.value for item in app.warning)
        assert app.session_state['block'].rows[0][0] == 'Independent'
    else:
        assert not app.warning and not app.dataframe
        assert app.session_state['block'].rows == ()


def test_acknowledged_lineage_requires_the_same_row_tokens_and_exact_snapshot():
    from app.monthly_report_row_cards_ui import _same_edit_lineage

    old = (('North', 'High', 'Inspect pump'),)
    middle = (('', 'High', 'Inspect pump'),)
    latest = (('', '', 'Inspect pump'),)
    delivery = {'input_action': 'edit', 'input_tokens': ('row-1',),
                'input_active': 'row-1', 'baseline': old, 'expected': middle,
                'result': latest, 'intermediates': (old, middle)}
    assert _same_edit_lineage(delivery, old, ('row-1',), 'row-1')
    assert _same_edit_lineage(delivery, latest, ('row-1',), 'row-1')
    assert not _same_edit_lineage(delivery, latest, ('row-2',), 'row-1')
    assert not _same_edit_lineage(delivery, latest, ('row-1',), 'row-2')
    assert not _same_edit_lineage(delivery, (('Independent', '', ''),), ('row-1',), 'row-1')
    assert not _same_edit_lineage({**delivery, 'input_action': 'remove'}, latest, ('row-1',), 'row-1')
