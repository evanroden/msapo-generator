"""Picture "leave for correction" deferrals are durable draft state (R4b).

A deferral must survive save/load and reload, keep blocking generation, and
the gate must name the deferred picture and point at the Correction controls.
Resolving (approve/replace/remove) clears it; a stale deferral for a picture
that no longer exists must not linger or block.
"""
from dataclasses import asdict, replace
from io import BytesIO

from PIL import Image
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_picture_batch_ui as batch
from app.monthly_report_asset_review import (
    approve_asset, asset_fingerprint, defer_asset, deferred_asset_indexes,
    pending_asset_indexes,
)
from app.monthly_report_checks import preflight
from app.monthly_report_guided import generation_block_actions, review_message
from app.monthly_report_library import LibraryError, asset_reference, draft_from_dict
from app.monthly_report_model import (
    BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, SectionSpec, synthetic_profiles,
)
from app.monthly_report_saved_pictures_ui import remove_saved_picture
from app.monthly_report_setup import new_month_draft


def sample(count=3):
    assets = {}
    for i in range(count):
        out = BytesIO(); Image.new('RGB', (20, 20), (i, 30, 40)).save(out, format='PNG')
        raw = out.getvalue(); assets[asset_reference(raw, 'png')] = raw
    block = ResolvedBlock('vendor_reports', 'This month', asset_hashes=tuple(assets),
                          asset_captions=tuple(f'Inspection {i}' for i in range(count)))
    section = SectionSpec('subcontractors', '6', 'Vendor reports', (BlockSpec('vendor_reports', 'pdf_pages'),))
    draft = ReportDraft(synthetic_profiles()[0], ReportPeriod(2026, 10), 'Synthetic operator', (section,), (block,))
    return draft, assets


def deferred_draft():
    draft, assets = sample()
    draft, entries, identity = batch._manifest(draft, 'epoch')
    selected, _images, fallback = batch._choose(draft, assets, entries, ())
    assert selected and not fallback
    request = {'identity': identity, 'entries': selected, 'left': (selected[1],)}
    return batch._apply(draft, assets, 'epoch', request), assets


def test_apply_records_deferral_in_the_draft_not_session_state():
    draft, _assets = deferred_draft()
    block = draft.blocks[0]
    assert deferred_asset_indexes(block) == (1,)
    assert pending_asset_indexes(block) == (1,)
    assert block.client_asset_deferrals == (asset_fingerprint(block, 1),)


def test_deferral_survives_draft_save_load_round_trip():
    draft, _assets = deferred_draft()
    loaded = draft_from_dict(asdict(draft))
    assert loaded.blocks[0].client_asset_deferrals == draft.blocks[0].client_asset_deferrals
    assert deferred_asset_indexes(loaded.blocks[0]) == (1,)
    # Deferral is review metadata: it must not change the content digest,
    # exactly like approval receipts.
    assert loaded.blocks[0].fingerprint == draft.blocks[0].fingerprint
    assert replace(loaded.blocks[0], client_asset_deferrals=()).fingerprint == loaded.blocks[0].fingerprint


@pytest.mark.parametrize('value', ['not-a-list', [1], ['x' * 100_000], [None]])
def test_invalid_saved_deferrals_are_rejected(value):
    draft, _assets = deferred_draft()
    record = asdict(draft)
    record['blocks'][0]['client_asset_deferrals'] = value
    with pytest.raises(LibraryError):
        draft_from_dict(record)


def test_approving_a_deferred_picture_clears_its_deferral():
    draft, _assets = deferred_draft()
    approved = approve_asset(draft.blocks[0], 1)
    assert deferred_asset_indexes(approved) == ()
    assert pending_asset_indexes(approved) == ()


def test_removing_a_deferred_picture_clears_its_deferral():
    draft, _assets = deferred_draft()
    removed = remove_saved_picture(draft.blocks[0], 1)
    assert len(removed.asset_hashes) == 2
    assert deferred_asset_indexes(removed) == ()
    assert not removed.client_asset_deferrals


def test_replaced_picture_does_not_inherit_or_keep_a_stale_deferral():
    draft, assets = deferred_draft()
    block = draft.blocks[0]
    out = BytesIO(); Image.new('RGB', (20, 20), (99, 30, 40)).save(out, format='PNG')
    raw = out.getvalue(); ref = asset_reference(raw, 'png')
    replaced = replace(block, asset_hashes=(block.asset_hashes[0], ref, block.asset_hashes[2]))
    from app.monthly_report_asset_review import normalize_asset_reviews
    normalized = normalize_asset_reviews(replaced)
    # The replacement is ordinary pending work, not deferred, and no stale
    # deferral fingerprint lingers in the saved record.
    assert deferred_asset_indexes(normalized) == ()
    assert normalized.client_asset_deferrals == ()
    assert pending_asset_indexes(normalized) == (1,)


def test_gate_names_the_deferred_picture_and_points_at_correction_controls():
    draft, _assets = deferred_draft()
    checks = preflight(draft)
    gate = [check for check in checks if check.code == 'client_pages']
    assert len(gate) == 1 and gate[0].blocking
    assert 'picture 2' in gate[0].message
    assert 'left for correction' in gate[0].message
    assert 'Correction controls' in gate[0].message
    assert 'Correction controls' in review_message(gate[0], draft)
    actions = generation_block_actions(draft, conflict=False, checks=checks, warnings_ok=True)
    picture_actions = [a for a in actions if a[1] == '#report-review']
    assert picture_actions
    assert any('Correction controls' in message and 'picture 2' in message
               for message, _target, _label in picture_actions)


def test_gate_keeps_plain_wording_when_nothing_is_deferred():
    draft, _assets = sample()
    checks = preflight(draft)
    gate = [check for check in checks if check.code == 'client_pages']
    assert len(gate) == 1
    assert 'left for correction' not in gate[0].message
    assert 'Correction controls' not in gate[0].message


def test_deferred_and_ordinary_pending_are_both_named_at_the_gate():
    draft, _assets = sample(4)
    block = defer_asset(draft.blocks[0], 2)
    draft = replace(draft, blocks=(block,))
    gate = [check for check in preflight(draft) if check.code == 'client_pages']
    assert len(gate) == 1
    assert 'picture 3' in gate[0].message and 'Correction controls' in gate[0].message
    assert '3 new or changed pictures' in gate[0].message


APP = '''
import streamlit as st
from test_monthly_report_picture_deferral_persistence import sample
from app.monthly_report_picture_batch_ui import review_picture_batch
from picture_batch_test_adapter import install
if 'draft' not in st.session_state:
 st.session_state.draft, st.session_state.assets = sample(3)
with install():
 st.session_state.draft = review_picture_batch(st.session_state.draft, st.session_state.assets, 'synthetic', lambda k, v: k, incarnation='epoch')
'''


def submit(app):
    return next(b for b in app.button if b.label.startswith(('Confirm these', 'Confirm this')))


def test_deferral_survives_a_fresh_session_reload():
    app = AppTest.from_string(APP).run()
    app.checkbox[1].check()
    submit(app).click().run()
    assert not app.exception
    draft = app.session_state.draft
    assert deferred_asset_indexes(draft.blocks[0]) == (1,)
    # Simulate a browser reload: brand-new session state, draft restored
    # from its saved record only.
    restored = draft_from_dict(asdict(draft))
    fresh = AppTest.from_string(APP).run()
    fresh.session_state.draft = restored
    fresh.session_state.assets = app.session_state.assets
    fresh.run()
    assert not fresh.exception
    assert deferred_asset_indexes(fresh.session_state.draft.blocks[0]) == (1,)
    # The deferred picture is offered through the correction path, not the
    # ordinary group, and the UI names it with the Correction controls.
    assert any('Correction controls' in c.value and 'picture 2' in c.value for c in fresh.caption)
    assert any(b.label.startswith('Remove picture 2') for b in fresh.button)
    gate = [check for check in preflight(fresh.session_state.draft) if check.code == 'client_pages']
    assert gate and gate[0].blocking


def test_rejected_batch_persists_left_choices_in_the_draft(monkeypatch):
    app = AppTest.from_string(APP).run()
    app.checkbox[0].check()
    original = batch._read_picture
    def boom(*args):
        if args[2][1] == 1:
            raise OSError('Synthetic unreadable picture')
        return original(*args)
    monkeypatch.setattr(batch, '_read_picture', boom)
    submit(app).click().run()
    assert not app.exception
    draft = app.session_state.draft
    assert deferred_asset_indexes(draft.blocks[0]) == (0,)
    assert 0 in pending_asset_indexes(draft.blocks[0])
    assert any('left for correction' in w.value for w in app.warning)
    # And it is in the saved record, not only this session.
    assert deferred_asset_indexes(draft_from_dict(asdict(draft)).blocks[0]) == (0,)


def test_facility_contacts_survive_month_rollover():
    draft, _assets = sample()
    contacts = ResolvedBlock(
        'contact_matrix', 'This month',
        rows=(('Demo North', 'Asset Manager', 'QA Lead Person', 'qa@example.invalid', '202-555-0100'),),
        references=('directory:qa-demonstration:3', 'directory-site:demo-north:qa-north'))
    section = SectionSpec('organization', '2', 'Organization', (BlockSpec('contact_matrix', 'table'),))
    draft = replace(draft, sections=(*draft.sections, section), blocks=(*draft.blocks, contacts))
    following = new_month_draft(draft, ReportPeriod(2026, 11))
    carried = next(b for b in following.blocks if b.key == 'contact_matrix')
    assert carried.rows == contacts.rows
    assert carried.references == contacts.references
