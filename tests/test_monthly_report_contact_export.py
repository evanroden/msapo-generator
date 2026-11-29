"""Lossless contact-only export and actual organization UI integration."""
from dataclasses import replace
import json
import pytest
from streamlit.testing.v1 import AppTest
from app.monthly_report_model import BlockSpec,ColumnSpec,ResolvedBlock,ReportTable
from app.monthly_report_contact_export import encode_contacts
from tests.test_monthly_report_organization_ui import SCRIPT,click


@pytest.fixture(autouse=True)
def restore_capability():
    import app.monthly_report_contact_capability as cap
    original=cap.can_create_contact_fields
    yield
    cap.can_create_contact_fields=original


def test_exact_positional_contact_only_payload():
    spec=BlockSpec('contact_matrix','table',columns=(ColumnSpec('a','Name'),ColumnSpec('b','Name'),ColumnSpec('c','')))
    block=ResolvedBlock('contact_matrix','This month',text='Notes\n\nLine 3\tKeep spaces  ',
        rows=(('Zoë','', 'a\nb'), ('uneven',)),extra_tables=(ReportTable(('', 'Role'), (('', 'Lead\nBackup'),('', '')),'PRIVATE-REFERENCE'),),
        asset_hashes=('PRIVATE-ASSET',),references=('PRIVATE-SOURCE',))
    payload=json.loads(encode_contacts(spec,block))
    assert payload=={'schema':'msapo-contact-cells-v1','notes':block.text,'tables':[
        {'kind':'primary','columns':['Name','Name',''],'rows':[['Zoë','','a\nb'],['uneven']]},
        {'kind':'extra','columns':['','Role'],'rows':[['','Lead\nBackup'],['','']]}]}
    assert b'PRIVATE' not in encode_contacts(spec,block)
    assert len(payload)==3
    with pytest.raises(ValueError):encode_contacts(spec,replace(block,key='subcontractor_matrix'))


def unsupported_script():
    return SCRIPT.replace('updated = render_organization', '''
import app.monthly_report_contact_capability as cap
cap.can_create_contact_fields = lambda draft: False
updated = render_organization''')


def test_closed_unsupported_has_exact_contact_only_download_and_no_mutation():
    app=AppTest.from_string(unsupported_script()).run()
    assert not app.exception
    prepare(app)
    assert any('no direct plain native table prototype' in x.value for x in app.warning)
    assert len(app.get('download_button'))==1
    payload=json.loads(app.code[0].value)
    assert payload['notes']=='Use the listed escalation order.'
    assert payload['tables'][0]['rows']==[['Operator','Synthetic Person']]
    assert 'Unrelated monthly work' not in app.code[0].value
    assert app.session_state['blocks']==app.session_state['original']


def test_open_editor_withholds_export_then_done_exports_latest_cells_and_notes():
    app=AppTest.from_string(unsupported_script()).run()
    click(app,'Edit contacts')
    assert not app.get('download_button')
    assert any('Finish contact and note edits' in x.value for x in app.caption)
    # Direct summary Edit buttons can leave a row active. Choose the card action.
    edits=[b for b in app.button if b.label=='Edit contact']
    if edits:edits[0].click().run()
    name=next(t for t in app.text_input if t.label=='Name')
    name.set_value('Latest Synthetic').run()
    note=next(t for t in app.text_area if t.label=='Notes included with this part')
    note.set_value('Updated notes\nPreserved line').run()
    assert not app.get('download_button')
    click(app,'Done')
    assert not app.exception
    # Deferred close can settle on one follow-up passive run.
    app.run()
    prepare(app)
    assert len(app.get('download_button'))==1
    payload=json.loads(app.code[0].value)
    assert payload['notes']=='Updated notes\nPreserved line'
    assert payload['tables'][0]['rows']==[['Operator','Latest Synthetic']]
    assert app.session_state['blocks']['activity_summary']==app.session_state['original']['activity_summary']


def test_unverified_source_not_claimed_absent_geometry():
    script=unsupported_script().replace('cap.can_create_contact_fields = lambda draft: False', '''
def failure(draft): raise ValueError('Invented unreadable source')
cap.can_create_contact_fields = failure''')
    app=AppTest.from_string(script).run()
    assert not app.exception
    prepare(app)
    assert any('could not be verified' in x.value for x in app.warning)
    assert not any('has no native table layout' in x.value for x in app.warning)
    prepare(app)
    assert len(app.get('download_button'))==1


def test_supported_design_no_export_or_diagnosis():
    app=AppTest.from_string(unsupported_script().replace('lambda draft: False','lambda draft: True')).run()
    assert not app.exception and not app.get('download_button')
    assert not app.warning


def test_source_capability_rechecked_each_rerun():
    script=unsupported_script().replace('lambda draft: False',"lambda draft: st.session_state.get('supported',False)")
    app=AppTest.from_string(script).run()
    prepare(app)
    assert len(app.get('download_button'))==1
    app.session_state['supported']=True
    app.run()
    assert not app.get('download_button')


@pytest.mark.parametrize('mode',['pending','native-field','notes-recovery','structured-notes'])
def test_pending_or_structured_input_withholds_export_without_state_mutation(mode):
    setup={
      'pending':"st.session_state['test_contacts_contact_matrix_'+_rich_text_scope('test')+'_compact_editor_key']='bound'; st.session_state['bound']={'pending':{'expected':(), 'result':('new',)}}",
      'native-field':"st.session_state['test_contacts_contact_matrix_'+_rich_text_scope('test')+'_compact_editor_key']='bound'; st.session_state['bound']={'fields':(('new_native','old'),)}; st.session_state['new_native']='new'",
      'notes-recovery':"st.session_state[_rich_text_editor_key('test', blocks['contact_matrix'])+'_explicitly_edited_recovery']={'text':'new note'}",
      'structured-notes':"blocks=dict(blocks); blocks['contact_matrix']=replace(blocks['contact_matrix'],ai_paragraphs=('proof-structured',))",
    }[mode]
    # Render export directly to inspect safeguards without the parent consuming
    # pending editor receipts first. No mutator is called in this path.
    script=unsupported_script().split('updated = render_organization')[0]+'''
from app.monthly_report_guided import _rich_text_scope,_rich_text_editor_key
from app.monthly_report_contact_export_ui import render_contact_export
'''+setup+'''
render_contact_export(draft,specs['contact_matrix'],blocks['contact_matrix'],'test')
'''
    app=AppTest.from_string(script).run()
    prepare(app)
    assert not app.exception
    assert not app.get('download_button') and not app.code


def test_missing_prepared_by_exposes_no_contacts():
    script=unsupported_script().split('updated = render_organization')[0]+'''
from app.monthly_report_contact_export_ui import render_contact_export
render_contact_export(replace(draft,prepared_by=''),specs['contact_matrix'],blocks['contact_matrix'],'test')
'''
    app=AppTest.from_string(script).run()
    assert not app.exception and not app.code and not app.warning


def prepare(app):
    control=next((x for x in app.button if x.label=='Check contact layout and prepare export'),None)
    if control is not None:
        control.click().run()


@pytest.mark.parametrize('value',['\ud800','\udfff'])
def test_surrogate_refuses_without_replacement(value):
    spec=BlockSpec('contact_matrix','table')
    block=ResolvedBlock('contact_matrix','This month',text=value)
    with pytest.raises(ValueError,match='invalid Unicode'):
        encode_contacts(spec,block)
    assert block.text==value


@pytest.mark.parametrize('error',[TypeError,AttributeError,RuntimeError])
def test_unexpected_source_exception_is_unverifiable(error):
    script=unsupported_script().replace('cap.can_create_contact_fields = lambda draft: False',
        f"def fail(draft): raise {error.__name__}('private/path')\ncap.can_create_contact_fields=fail")
    app=AppTest.from_string(script).run()
    assert not app.exception
    prepare(app)
    assert any('could not be verified' in x.value for x in app.warning)
    assert not any('private/path' in x.value for x in app.warning)
    prepare(app)
    assert len(app.get('download_button'))==1


def test_crlf_exact_export_and_mismatched_delivered_note_holds():
    block=ResolvedBlock('contact_matrix','This month',text='Line1\r\nLine2',extra_tables=(ReportTable(('X',),(('v\r\nw',),)),))
    value=json.loads(encode_contacts(BlockSpec('contact_matrix','image_page'),block))
    assert value['notes']==block.text and value['tables'][0]['rows'][0][0]=='v\r\nw'
    script=unsupported_script().split('updated = render_organization')[0]+'''
from app.monthly_report_contact_export_ui import render_contact_export
from app.monthly_report_guided import _rich_text_editor_key
block=replace(blocks['contact_matrix'],text='line1\\r\\nline2')
st.session_state[_rich_text_editor_key('test',block)]='line1\\nline2'
render_contact_export(draft,specs['contact_matrix'],block,'test')
'''
    app=AppTest.from_string(script).run()
    assert not app.exception and not app.get('download_button') and not app.code


def test_export_not_prepared_until_explicit_request():
    app=AppTest.from_string(unsupported_script()).run()
    assert not app.code and not app.get('download_button')
    prepare(app)
    assert app.code and app.get('download_button')


def test_invalid_unicode_ui_does_not_crash_or_offer_download():
    script=unsupported_script().replace('updated = render_organization',"if not st.session_state.get('injected'):\n blocks=dict(blocks); blocks['contact_matrix']=replace(blocks['contact_matrix'],text=chr(0xd800)); st.session_state['injected']=True\nupdated = render_organization")
    app=AppTest.from_string(script).run()
    prepare(app)
    assert not app.exception and not app.code and not app.get('download_button')
    assert any('does not repair invalid encoding' in x.value for x in app.warning)
    assert app.session_state['blocks']['contact_matrix'].text==chr(0xd800)
    assert app.session_state['blocks']['activity_summary']==app.session_state['original']['activity_summary']


def test_actual_missing_and_none_source_semantics(monkeypatch,tmp_path):
    from scripts.qa_four_slot_recovery_fixture import build_sources
    from tests.test_monthly_report_start_import import start_app,save_start
    from tests.test_monthly_report_four_slot_recovery import route
    from app.monthly_report_contact_capability import can_create_contact_fields
    from app import monthly_report_designs as designs
    first,_=build_sources(tmp_path/'sources')
    app=start_app(monkeypatch,tmp_path,first);route(app);draft=save_start(app)
    # A normal builtin source returns None and is supported, not false.
    from app.monthly_report_model import synthetic_profiles,ReportDraft,ReportPeriod,default_sections
    builtin=ReportDraft(synthetic_profiles()[0],ReportPeriod(2026,9),'Synthetic',default_sections(),())
    assert can_create_contact_fields(builtin) is True
    monkeypatch.setattr(designs,'source_for',lambda _:tmp_path/'missing.docx')
    with pytest.raises((ValueError,OSError)):
        can_create_contact_fields(draft)


def test_explicit_check_only_calls_capability_on_button():
    script=unsupported_script().replace('cap.can_create_contact_fields = lambda draft: False',"def check(draft): st.session_state['calls']=st.session_state.get('calls',0)+1; return False\ncap.can_create_contact_fields=check")
    app=AppTest.from_string(script).run()
    assert app.session_state.filtered_state.get('calls',0)==0
    app.run();assert app.session_state.filtered_state.get('calls',0)==0
    prepare(app);assert app.session_state['calls']==1
    app.run();assert app.session_state['calls']==1
    assert not app.get('download_button')


@pytest.mark.parametrize('rows,eligible',[((),False),((('', ''),),True)])
def test_empty_row_eligibility(rows,eligible):
    script=unsupported_script().replace('updated = render_organization',"blocks=dict(blocks); blocks['contact_matrix']=replace(blocks['contact_matrix'],extra_tables=(ReportTable(('Role','Name'),"+repr(rows)+"),))\nupdated = render_organization")
    app=AppTest.from_string(script).run()
    assert any(b.label=='Check contact layout and prepare export' for b in app.button)==eligible
    if eligible:
        prepare(app)
        assert json.loads(app.code[0].value)['tables'][0]['rows']==[['','']]
