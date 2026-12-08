"""Cancel editing discards a row-card session's changes; Close still commits.

Served #301 evidence: row-card editors (proposals, contacts, vendor contacts,
RFI/requests, capital, service calls) offered only "Close editing", which
committed partial edits. The Training editor's explicit Save/Cancel semantics
are the model: Cancel restores the row's pre-edit values exactly, including
autosaves that fired while typing.
"""
from dataclasses import replace
from datetime import date

import pytest
from streamlit.testing.v1 import AppTest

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

RFI_ROWS = (('North', 'Replace the failed pump seal', 'Open'),
            ('South', 'Confirm the winter chemical order', 'Answered'))

ONSITE_ROWS = (('00042', '2026-09-12', 'North plant', 'Inspect pump', 'P-0007'),)


def spec_for(key):
    if key == 'proposals':
        return BlockSpec(key, 'table', columns=tuple(ColumnSpec(str(n), title) for n, title in enumerate(PROPOSAL_COLUMNS)))
    return next(spec for section in default_sections() for spec in section.blocks if spec.key == key)


def workspace(key='proposals', rows=None, *, extra=False):
    spec = spec_for(key)
    if rows is None:
        rows = {'proposals': PROPOSAL_ROWS, 'rfi_matrix': RFI_ROWS, 'service_calls': ONSITE_ROWS}[key]
    block = ResolvedBlock(key, 'This month', rows=() if extra else rows, references=('synthetic-owned-source',))
    if extra:
        block = replace(block, extra_tables=(ReportTable(tuple(c.title for c in spec.columns), rows, 'native-table-origin'),))
    return AppTest.from_string(SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()


def button(app, label, index=0):
    return [item for item in app.button if item.label == label][index]


def field(app, title, kind='text_input'):
    return next(item for item in getattr(app, kind) if item.label == title)


def press(app, label, index=0):
    button(app, label, index).click().run()
    assert not app.exception
    return app


def rows(app):
    return app.session_state['block'].rows


# --- Proposals ---------------------------------------------------------------

def test_cancel_discards_autosaved_proposal_edit_and_restores_originals():
    app = workspace()
    press(app, 'Edit proposal')
    field(app, 'Decision').set_value('Partial decision typed then abandoned').run()
    assert rows(app)[0][5] == 'Partial decision typed then abandoned'  # autosave fired
    press(app, 'Cancel editing')
    assert rows(app) == PROPOSAL_ROWS
    assert not app.text_input and not app.text_area
    assert button(app, 'Edit proposal')  # the row's open control is back
    app.run()  # reload-equivalent: persisted values stay the originals
    assert rows(app) == PROPOSAL_ROWS
    press(app, 'Edit proposal')
    assert field(app, 'Decision').value == 'Awaiting review'


def test_same_event_cancel_overrides_the_blur_delivery():
    app = workspace()
    press(app, 'Edit proposal')
    field(app, 'Decision').set_value('Typed but never blurred')
    press(app, 'Cancel editing')  # the click delivers the field first
    assert rows(app) == PROPOSAL_ROWS
    assert not app.text_input


def test_close_editing_still_commits_the_session():
    app = workspace()
    press(app, 'Edit proposal')
    field(app, 'Decision').set_value('Approved with the named condition').run()
    press(app, 'Close editing')
    assert rows(app)[0][5] == 'Approved with the named condition'
    assert rows(app)[1] == PROPOSAL_ROWS[1]


def test_switch_preserves_first_row_then_cancel_discards_only_second():
    app = workspace()
    press(app, 'Edit proposal')
    field(app, 'Technical Notes', 'text_area').set_value('First row note delivered with other Edit.')
    press(app, 'Edit proposal')  # switch to the second row; first edit commits
    assert rows(app)[0][-1] == 'First row note delivered with other Edit.'
    field(app, 'Decision').set_value('Second row partial decision').run()
    assert rows(app)[1][5] == 'Second row partial decision'
    press(app, 'Cancel editing')
    assert rows(app)[0][-1] == 'First row note delivered with other Edit.'
    assert rows(app)[1] == PROPOSAL_ROWS[1]


def test_add_then_cancel_leaves_no_new_proposal():
    app = workspace()
    press(app, 'Add proposal')
    field(app, 'Proposal #').set_value('0009').run()
    assert len(rows(app)) == 3  # the draft materialized on blur
    press(app, 'Cancel editing')
    assert rows(app) == PROPOSAL_ROWS


def test_cancel_blank_add_closes_without_a_row():
    app = workspace()
    press(app, 'Add proposal')
    press(app, 'Cancel editing')
    assert rows(app) == PROPOSAL_ROWS
    assert not app.text_input


def test_clearing_every_field_then_cancel_restores_the_row():
    app = workspace()
    press(app, 'Edit proposal')
    for kind in ('text_input', 'text_area'):
        for item in getattr(app, kind):
            item.set_value('')
    app.run()
    assert rows(app) == (PROPOSAL_ROWS[1],)  # cleared row left the table
    press(app, 'Cancel editing')
    assert rows(app) == PROPOSAL_ROWS


def test_remove_other_row_then_cancel_keeps_removal_and_restores_active_row():
    app = workspace()
    press(app, 'Edit proposal')
    field(app, 'Decision').set_value('Partial decision').run()
    press(app, 'Remove proposal', 1)
    assert len(rows(app)) == 1 and rows(app)[0][0] == '0007'
    press(app, 'Cancel editing')
    assert rows(app) == (PROPOSAL_ROWS[0],)  # removal stands; active row restored


def test_edit_after_cancel_commits_normally():
    app = workspace()
    press(app, 'Edit proposal')
    field(app, 'Decision').set_value('Abandoned decision').run()
    press(app, 'Cancel editing')
    press(app, 'Edit proposal')
    field(app, 'Decision').set_value('Kept decision').run()
    press(app, 'Close editing')
    assert rows(app)[0][5] == 'Kept decision'


def test_cancel_restores_extra_table_proposal():
    app = workspace(extra=True)
    press(app, 'Edit proposal')
    field(app, 'Decision').set_value('Partial extra-table decision').run()
    assert app.session_state['block'].extra_tables[0].rows[0][5] == 'Partial extra-table decision'
    press(app, 'Cancel editing')
    assert app.session_state['block'].extra_tables[0].rows == PROPOSAL_ROWS


# --- RFI / requests ----------------------------------------------------------

def test_cancel_discards_request_edit():
    app = workspace('rfi_matrix')
    press(app, 'Edit request')
    field(app, 'Requested item', 'text_area').set_value('Partial RFI test').run()
    assert rows(app)[0][1] == 'Partial RFI test'
    press(app, 'Cancel editing')
    assert rows(app) == RFI_ROWS
    assert not app.text_input and not app.text_area
    press(app, 'Edit request')
    assert field(app, 'Requested item', 'text_area').value == 'Replace the failed pump seal'


def test_add_request_then_cancel_leaves_no_request():
    app = workspace('rfi_matrix')
    press(app, 'Add request')
    field(app, 'Requested item', 'text_area').set_value('A request typed then abandoned').run()
    assert len(rows(app)) == 3
    press(app, 'Cancel editing')
    assert rows(app) == RFI_ROWS


# --- Service calls -----------------------------------------------------------

def test_cancel_restores_onsite_date_and_task():
    app = workspace('service_calls')
    press(app, 'Edit onsite call')
    field(app, 'Task Code-Description', 'text_area').set_value('Partial task text').run()
    field(app, 'Finish Date', 'date_input').set_value(date(2026, 9, 20)).run()
    assert rows(app)[0][1] == '2026-09-20'
    press(app, 'Cancel editing')
    assert rows(app) == ONSITE_ROWS
    press(app, 'Edit onsite call')
    assert field(app, 'Finish Date', 'date_input').value == date(2026, 9, 12)


# --- Contacts ----------------------------------------------------------------

CONTACT_SCRIPT = '''
from dataclasses import replace
import streamlit as st
from app.monthly_report_model import ReportPeriod, BlockSpec, synthetic_draft, synthetic_profiles
from app.monthly_report_ui import _field
from app.monthly_report_visual_ui import edit_contacts
block = st.session_state['block']
spec = BlockSpec(block.key, 'image_page')
draft = replace(synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9)),
    prepared_by='Synthetic Reviewer', blocks=(block,))
draft = st.session_state.setdefault('compact_draft', draft)
changed = edit_contacts(draft, spec, draft.blocks[0], 'compact', {}, _field, show_preview=False)
st.session_state['compact_draft'] = replace(draft, blocks=(changed,))
st.session_state['block'] = changed
'''

CONTACT_ROWS = (('Invented North Contact', 'Asset Manager', '202-555-0100'),
                ('Invented South Contact', 'Facility Lead', '202-555-0199'))


def contact_workspace(*, vendor=True):
    app = AppTest.from_string(CONTACT_SCRIPT, default_timeout=30)
    table = ReportTable(('Name', 'Role', 'Phone'), CONTACT_ROWS, 'synthetic-source:table-1')
    block = ResolvedBlock('subcontractor_matrix' if vendor else 'contact_matrix',
                          'This month', extra_tables=(table,), references=('synthetic-source',))
    app.session_state['block'] = block
    app.run()
    assert not app.exception
    return app


def contact_rows(app):
    return app.session_state['block'].extra_tables[0].rows


@pytest.mark.parametrize('vendor', [True, False])
def test_cancel_discards_contact_edit(vendor):
    app = contact_workspace(vendor=vendor)
    noun = 'vendor contact' if vendor else 'contact'
    press(app, 'Edit ' + noun)
    field(app, 'Name').set_value('Invented Vendor Contactx').run()
    assert contact_rows(app)[0][0] == 'Invented Vendor Contactx'  # autosave fired
    press(app, 'Cancel editing')
    assert contact_rows(app) == CONTACT_ROWS
    assert not app.text_input
    app.run()
    assert contact_rows(app) == CONTACT_ROWS
    press(app, 'Edit ' + noun)
    assert field(app, 'Name').value == 'Invented North Contact'


def test_contact_close_still_commits():
    app = contact_workspace()
    press(app, 'Edit vendor contact')
    field(app, 'Phone').set_value('202-555-0111').run()
    press(app, 'Close editing')
    assert contact_rows(app)[0][2] == '202-555-0111'
    assert contact_rows(app)[1] == CONTACT_ROWS[1]


def test_contact_switch_then_cancel_discards_only_second():
    app = contact_workspace()
    press(app, 'Edit vendor contact')
    field(app, 'Phone').set_value('202-555-0111').run()
    press(app, 'Edit vendor contact')  # switch to South; North edit commits
    assert contact_rows(app)[0][2] == '202-555-0111'
    field(app, 'Name').set_value('Partial South rename').run()
    press(app, 'Cancel editing')
    assert contact_rows(app)[0][2] == '202-555-0111'
    assert contact_rows(app)[1] == CONTACT_ROWS[1]


def test_contact_add_then_cancel_leaves_no_new_contact():
    app = contact_workspace()
    press(app, 'Add vendor contact')
    field(app, 'Name').set_value('Typed then abandoned').run()
    assert len(contact_rows(app)) == 3
    press(app, 'Cancel editing')
    assert contact_rows(app) == CONTACT_ROWS


# --- Directory-bound contacts: Cancel must revert the shared correction too,
# whether the editor was opened from its card or from the summary action.

ORG_SCRIPT = '''
from dataclasses import replace
import streamlit as st
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles
from app.monthly_report_organization_ui import render_organization
from app.monthly_report_ui import _field
from app.monthly_report_directory import CONTACT_SPEC
blocks = st.session_state['blocks']
draft = replace(synthetic_draft(synthetic_profiles()[1], ReportPeriod(2026,9)),
                prepared_by='Synthetic Reviewer', blocks=tuple(blocks.values()))
st.session_state['blocks'] = render_organization(draft, blocks, {'contact_matrix':CONTACT_SPEC},
    'standing_receipt', {}, _field, lambda s,b:b, show_preview=False)
'''


def _directory_workspace(monkeypatch, tmp_path):
    from app import monthly_report_directory as directory
    from app.monthly_report_model import synthetic_profiles
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[1]
    sites = tuple(directory.DirectorySite(f.key, f.title, contacts=(
        directory.DirectoryContact('Operator', f'Invented {i}', 'old', ''),))
        for i, f in enumerate(profile.facilities))
    original = directory.save_directory(profile.contract, sites, expected_revision=0,
                                        actor='Synthetic Reviewer', confirmed=True)
    before, missing = directory.contact_block(original, profile.facilities)
    assert not missing
    before = replace(before, source='Library')
    app = AppTest.from_string(ORG_SCRIPT)
    app.session_state['blocks'] = {'contact_matrix': before}
    app.run()
    assert not app.exception
    return app, profile, original, before


def _org_press(app, label):
    next(b for b in app.button if b.label == label).click().run()
    assert not app.exception


def _org_field(app, label):
    return next(w for w in app.text_input if w.label == label)


def _assert_directory_reverted(app, profile, original, before):
    from app import monthly_report_directory as directory
    assert not app.text_input
    assert app.session_state['blocks']['contact_matrix'].rows == before.rows
    latest = directory.load_directory(profile.contract)
    assert latest.sites[0].contacts[0].name == 'Invented 0'
    assert latest.sites[1] == original.sites[1]


def test_cancel_reverts_directory_bound_contact_edit(monkeypatch, tmp_path):
    from app import monthly_report_directory as directory
    app, profile, original, before = _directory_workspace(monkeypatch, tmp_path)
    _org_press(app, 'Edit contacts')
    _org_press(app, 'Edit contact')
    _org_field(app, 'Name').set_value('Invented 0x').run()
    assert not app.exception
    assert directory.load_directory(profile.contract).sites[0].contacts[0].name == 'Invented 0x'
    _org_press(app, 'Cancel editing')
    _assert_directory_reverted(app, profile, original, before)


def test_cancel_reverts_contact_opened_from_summary(monkeypatch, tmp_path):
    from app import monthly_report_directory as directory
    app, profile, original, before = _directory_workspace(monkeypatch, tmp_path)
    _org_press(app, 'Edit contact')
    _org_field(app, 'Name').set_value('Invented 0x').run()
    assert not app.exception
    assert directory.load_directory(profile.contract).sites[0].contacts[0].name == 'Invented 0x'
    _org_press(app, 'Cancel editing')
    _assert_directory_reverted(app, profile, original, before)


# --- Immediate reopen under production widget-state mirroring ----------------
# The served app mirrors registered widget values into a draft mirror and
# restores them at workflow start, so a cancelled session's text survives in
# session state under its field keys. Reopening must seed the editor from the
# draft row, never from that retained text; reopen-then-Close must not commit
# the cancelled value.

MIRRORED_SCRIPT = '''
from dataclasses import replace
from types import SimpleNamespace
import streamlit as st
from app.monthly_report_guided import _edit_content
from app.monthly_report_model import BlockSpec, ColumnSpec, ReportPeriod, ReportTable, ResolvedBlock, synthetic_draft, synthetic_profiles
from app.monthly_report_ui import _field, preserve_report_draft_state, restore_report_draft_state
restore_report_draft_state()
draft = st.session_state.setdefault('draft', synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9)))
block = st.session_state.setdefault('block', INITIAL)
spec = SPEC
changed = _edit_content(spec, block, SimpleNamespace(profile=draft.profile), 'row_test', {}, _field, draft)
st.session_state['result'] = changed
if st.session_state.get('commit', True):
    st.session_state['block'] = changed
preserve_report_draft_state(finalize=True)
'''


def mirrored_workspace(key='proposals', rows=None):
    spec = spec_for(key)
    if rows is None:
        rows = {'proposals': PROPOSAL_ROWS, 'rfi_matrix': RFI_ROWS, 'service_calls': ONSITE_ROWS}[key]
    block = ResolvedBlock(key, 'This month', rows=rows, references=('synthetic-owned-source',))
    return AppTest.from_string(MIRRORED_SCRIPT.replace('INITIAL', repr(block)).replace('SPEC', repr(spec))).run()


def test_cancelled_proposal_text_does_not_resurface_on_immediate_reopen():
    app = mirrored_workspace()
    press(app, 'Edit proposal')
    field(app, 'Technical Notes', 'text_area').set_value('Keep 99 gpm').run()
    assert rows(app)[0][-1] == 'Keep 99 gpm'  # autosave fired
    press(app, 'Cancel editing')
    assert rows(app) == PROPOSAL_ROWS
    press(app, 'Edit proposal')  # immediate reopen, no reload
    assert field(app, 'Technical Notes', 'text_area').value == 'Keep 45 gpm'
    press(app, 'Close editing')  # reopen-then-Close must not commit the cancelled text
    assert rows(app) == PROPOSAL_ROWS


def test_cancelled_request_text_does_not_resurface_on_immediate_reopen():
    app = mirrored_workspace('rfi_matrix')
    press(app, 'Edit request')
    field(app, 'Requested item', 'text_area').set_value('Cancelled RFI wording').run()
    assert rows(app)[0][1] == 'Cancelled RFI wording'
    press(app, 'Cancel editing')
    assert rows(app) == RFI_ROWS
    press(app, 'Edit request')
    assert field(app, 'Requested item', 'text_area').value == 'Replace the failed pump seal'
    press(app, 'Close editing')
    assert rows(app) == RFI_ROWS


def test_cancelled_onsite_date_does_not_resurface_on_immediate_reopen():
    app = mirrored_workspace('service_calls')
    press(app, 'Edit onsite call')
    field(app, 'Finish Date', 'date_input').set_value(date(2026, 9, 20)).run()
    assert rows(app)[0][1] == '2026-09-20'
    press(app, 'Cancel editing')
    assert rows(app) == ONSITE_ROWS
    press(app, 'Edit onsite call')
    assert field(app, 'Finish Date', 'date_input').value == date(2026, 9, 12)
    press(app, 'Close editing')
    assert rows(app) == ONSITE_ROWS


def test_switch_under_mirrored_state_keeps_first_row_edit():
    app = mirrored_workspace()
    press(app, 'Edit proposal')
    field(app, 'Technical Notes', 'text_area').set_value('First row note kept across switch.')
    press(app, 'Edit proposal')  # switch to the second row; first edit commits
    assert rows(app)[0][-1] == 'First row note kept across switch.'
    assert field(app, 'Technical Notes', 'text_area').value == 'Keep second source note'
    press(app, 'Close editing')
    assert rows(app)[0][-1] == 'First row note kept across switch.'
    assert rows(app)[1] == PROPOSAL_ROWS[1]


def test_closed_proposal_edit_shows_committed_value_on_reopen():
    app = mirrored_workspace()
    press(app, 'Edit proposal')
    field(app, 'Decision').set_value('Approved with the named condition').run()
    press(app, 'Close editing')
    press(app, 'Edit proposal')
    assert field(app, 'Decision').value == 'Approved with the named condition'
    press(app, 'Close editing')
    assert rows(app)[0][5] == 'Approved with the named condition'
