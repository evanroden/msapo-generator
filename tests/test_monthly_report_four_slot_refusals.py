"""Combined recovery refusal/admission controls, synthetic local UI only."""
from contextlib import contextmanager
from dataclasses import replace

import pytest

from app import monthly_report_library as library
from app.monthly_report_start_conflicts import image_conflicts, apply_replacements
from app.monthly_report_start_replay import merge_starting_drafts
from app.monthly_report_asset_review import pending_asset_indexes
from app.monthly_report_model import ReportDraft, ReportPeriod, ResolvedBlock, default_sections, synthetic_profiles
from scripts.qa_four_slot_recovery_fixture import SLOTS, LABELS
from tests.test_monthly_report_four_slot_recovery import combined, button, CONTINUE


def stage_all(app):
    for label in LABELS:
        button(app, 'Use incoming ' + label).click().run()
    assert not button(app, CONTINUE).disabled


def manifest(initial):
    return library._profile_path(initial.profile.contract, initial.profile.key) / 'manifest.json'


@pytest.mark.parametrize('failure', ['profile-cas', 'snapshot-race', 'source-change', 'write-failure'])
def test_final_combined_failure_preserves_source_and_prior_snapshot(combined, monkeypatch, failure):
    app, initial, manual, first, second = combined
    before = manifest(initial).read_bytes()
    raw = (first.read_bytes(), second.read_bytes())
    stage_all(app)
    real_save = library.save_report_setup
    if failure == 'profile-cas':
        def competing(*args, **kwargs):
            current = library.load_profile(initial.profile.contract, initial.profile.key)
            library.save_profile(current.profile, expected_revision=current.revision,
                                 actor='Other synthetic editor', confirmed=True)
            return real_save(*args, **kwargs)
        monkeypatch.setattr(library, 'save_report_setup', competing)
    elif failure == 'source-change':
        def changed(profile, draft, source, *args, **kwargs):
            source.write_bytes(source.read_bytes() + b'Synthetic staged-copy change')
            return real_save(profile, draft, source, *args, **kwargs)
        monkeypatch.setattr(library, 'save_report_setup', changed)
    elif failure == 'write-failure':
        real_write = library._atomic_write
        def refused(path, raw):
            if path == manifest(initial):
                raise OSError('Synthetic final publication failure')
            return real_write(path, raw)
        monkeypatch.setattr(library, '_atomic_write', refused)
    else:
        from app import monthly_report_start_conflicts as recovery
        real_guard = recovery.snapshot_guard
        @contextmanager
        def late_save(profile, period, revision, fingerprint):
            library.save_snapshot(initial, expected_revision=1, entered_editor='Other synthetic editor')
            with real_guard(profile, period, revision, fingerprint):
                yield
        monkeypatch.setattr(recovery, 'snapshot_guard', late_save)
    button(app, CONTINUE).click().run()
    assert not app.exception and app.error
    if failure != 'profile-cas':
        assert manifest(initial).read_bytes() == before
    # CAS may add a profile version, never an incoming contribution or picture.
    imported = library.load_imported_draft(initial.profile.contract, initial.profile.key)
    for slot in SLOTS:
        assert next(b for b in imported.blocks if b.key == slot) == next(b for b in initial.blocks if b.key == slot)
    saved = library.load_snapshot(initial.profile.contract, initial.profile.key, initial.period)
    assert saved.draft == initial
    assert saved.revision == (2 if failure == 'snapshot-race' else 1)
    assert (first.read_bytes(), second.read_bytes()) == raw
    assert all(not value for key, value in app.session_state.filtered_state.items()
               if key.endswith('_image_replacements'))


def test_combined_continue_decodes_once_inside_admission_without_cached_import(combined, monkeypatch):
    from app import monthly_report_start_import as importer, monthly_report_render_jobs as jobs
    from app.monthly_report_import import MappedImport
    from tests.test_monthly_report_start_import import save_start
    app, *_ = combined
    stage_all(app)
    real = importer.build_starting_import
    calls = []
    def counted(*args, **kwargs):
        assert getattr(jobs._WORK_LOCAL, 'active', False)
        calls.append(1)
        return real(*args, **kwargs)
    monkeypatch.setattr(importer, 'build_starting_import', counted)
    save_start(app)
    assert calls == [1]
    assert not any(isinstance(value, MappedImport) for value in app.session_state.filtered_state.values())


def test_combined_retry_failure_keeps_old_report_and_retires_all_choices(combined, monkeypatch):
    from app import monthly_report_render_jobs as jobs
    app, initial, *_ = combined
    before = manifest(initial).read_bytes()
    stage_all(app)
    monkeypatch.setattr(jobs, 'memory_headroom', lambda: 0)
    app.run()
    button(app, 'Retry report page comparison').click().run()
    assert not app.exception and button(app, CONTINUE).disabled
    assert not any(b.label.startswith('Use incoming ') for b in app.button)
    assert manifest(initial).read_bytes() == before
    monkeypatch.setattr(jobs, 'memory_headroom', lambda: None)
    app.run()
    for label in LABELS:
        assert any(b.label == 'Use incoming ' + label for b in app.button)
    assert button(app, CONTINUE).disabled


def pair():
    blocks = tuple(ResolvedBlock(slot, 'This month', asset_hashes=(slot + '.png',),
        references=('docx:' + 'a' * 64 + ':item-' + str(index).zfill(4),))
        for index, slot in enumerate(SLOTS, 1))
    old = ReportDraft(synthetic_profiles()[0], ReportPeriod(2026, 9), 'Synthetic', default_sections(), blocks)
    new = replace(old, blocks=tuple(replace(b, references=(b.references[0].replace('a' * 64, 'b' * 64),)) for b in blocks))
    return old, new


def context():
    return dict(verified=True, source_sha256='b' * 64, profile_revision=2,
                snapshot_revision=1, incarnation='combined-exact-source-review')


def test_all_equal_byte_independent_sources_still_need_four_explicit_choices():
    old, new = pair()
    conflicts = image_conflicts(old, new, None, **context())
    assert {c.slot for c in conflicts} == set(SLOTS)
    with pytest.raises(ValueError):
        merge_starting_drafts(old, new)
    decisions = {c.slot: c.binding for c in conflicts}
    result = merge_starting_drafts(apply_replacements(old, new, None, decisions, **context()), new)
    for slot in SLOTS:
        block = next(b for b in result.blocks if b.key == slot)
        assert len(block.asset_hashes) == 1 and pending_asset_indexes(block) == (0,)
        assert block.references == next(b for b in new.blocks if b.key == slot).references


def test_same_report_rows_are_ineligible_and_preserved_when_other_three_replace():
    old, new = pair()
    rows = (('Demo North', 'Engineer', 'Invented Person', '555-0100', ''),)
    old = replace(old, blocks=tuple(replace(b, rows=rows) if b.key == 'contact_matrix' else b for b in old.blocks))
    conflicts = image_conflicts(old, new, None, **context())
    assert {c.slot for c in conflicts} == set(SLOTS) - {'contact_matrix'}
    decisions = {c.slot: c.binding for c in conflicts}
    revised = apply_replacements(old, new, None, decisions, **context())
    assert next(b for b in revised.blocks if b.key == 'contact_matrix') == next(b for b in old.blocks if b.key == 'contact_matrix')
    assert next(b for b in revised.blocks if b.key == 'contact_matrix').rows == rows
    for slot in set(SLOTS) - {'contact_matrix'}:
        assert next(b for b in revised.blocks if b.key == slot) == next(b for b in new.blocks if b.key == slot)
    with pytest.raises(ValueError):
        apply_replacements(old, new, None, {**decisions, 'contact_matrix': 'forged'}, **context())


@pytest.mark.parametrize('reason', ['revision-aba', 'source-aba', 'cancel'])
def test_four_choices_retire_after_revision_source_change_or_upload_removal(combined, monkeypatch, reason):
    from io import BytesIO
    from app import monthly_report_section_ui as ui
    app, initial, _, first, second = combined
    stage_all(app)
    keys = {b.key for b in app.button if b.label.startswith('Use incoming ')}
    before = manifest(initial).read_bytes()
    raw = (first.read_bytes(), second.read_bytes())
    if reason == 'revision-aba':
        library.save_snapshot(replace(initial, prepared_by='Temporary synthetic editor'), expected_revision=1)
        library.save_snapshot(initial, expected_revision=2)
        app.run()
    else:
        real = ui.st.file_uploader
        state = {'raw': first.read_bytes() if reason == 'source-aba' else None}
        def upload(label, *args, **kwargs):
            if label != 'Starting report':
                return real(label, *args, **kwargs)
            if state['raw'] is None:
                # A user removing the upload fires the uploader's on_change in
                # the real app; this mock bypasses the widget, so record that
                # explicit choice the way the callback would.
                for key in tuple(ui.st.session_state):
                    if key.endswith('_stage'):
                        ui.st.session_state[key[:-6] + '_uploader_user_changed'] = True
                return None
            result = BytesIO(state['raw'])
            result.name, result.size = 'same-filename.docx', len(result.getvalue())
            return result
        monkeypatch.setattr(ui.st, 'file_uploader', upload)
        app.run()
        state['raw'] = second.read_bytes()
        app.run()
    if reason == 'source-aba':
        from tests.test_monthly_report_four_slot_recovery import route
        route(app)
    assert not app.exception and button(app, CONTINUE).disabled
    current_keys = {b.key for b in app.button if b.label.startswith('Use incoming ')}
    assert current_keys and current_keys.isdisjoint(keys)
    assert manifest(initial).read_bytes() == before
    assert (first.read_bytes(), second.read_bytes()) == raw


def test_four_slot_explicit_retry_is_one_shot_and_stale_retry_does_not_gain_admission(combined, monkeypatch):
    from app import monthly_report_render_jobs as jobs
    app, initial, *_ = combined
    before = manifest(initial).read_bytes()
    real = jobs.work_slot
    calls = []
    @contextmanager
    def gate(**kwargs):
        calls.append(kwargs)
        if not kwargs.get('review'):
            raise jobs.RenderBusy('Synthetic occupied slot')
        with real(**kwargs):
            yield
    monkeypatch.setattr(jobs, 'work_slot', gate)
    app.run()
    assert calls[-1] == {'preview': True, 'review': False}
    button(app, 'Retry report page comparison').click().run()
    assert calls[-1] == {'preview': True, 'review': True}
    for label in LABELS:
        assert any(b.label == 'Use incoming ' + label for b in app.button)
    app.run()
    assert calls[-1] == {'preview': True, 'review': False}
    scope_key = next(k for k in app.session_state.filtered_state if k.endswith('_image_review_scope'))
    prefix = scope_key.removesuffix('_image_review_scope')
    app.session_state[prefix + '_comparison_retry'] = 'obsolete-four-slot-review'
    app.run()
    assert calls[-1] == {'preview': True, 'review': False}
    assert prefix + '_comparison_retry' not in app.session_state.filtered_state
    assert button(app, CONTINUE).disabled
    assert manifest(initial).read_bytes() == before


@pytest.mark.parametrize('changed', ['source_sha256', 'profile_revision', 'snapshot_revision', 'incarnation', 'report'])
def test_all_four_equal_byte_bindings_reject_changed_context(changed):
    old, new = pair()
    values = context()
    decisions = {c.slot: c.binding for c in image_conflicts(old, new, None, **values)}
    assert len(decisions) == 4
    if changed == 'report':
        old = replace(old, prepared_by='Another synthetic editor')
    else:
        values[changed] = {'source_sha256': 'c' * 64, 'profile_revision': 3,
                           'snapshot_revision': 2, 'incarnation': 'new-review'}[changed]
    with pytest.raises(ValueError, match='changed after preview'):
        apply_replacements(old, new, None, decisions, **values)


def test_same_report_contact_rows_through_native_editor_then_three_recovery_choices(combined, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from app.monthly_report_model import ReportTable
    from tests.test_monthly_report_starting_replay_edits import repeat_saved_start
    from tests.test_monthly_report_four_slot_recovery import route
    from tests.test_monthly_report_start_import import save_start
    app, initial, manual, first, second = combined
    # Rows seeded without native geometry now generate via the standard
    # contact layout (#1174 owner decision, 2026-12-11).
    contact = next(b for b in initial.blocks if b.key == 'contact_matrix')
    table = ReportTable(('Facility', 'Role', 'Name', 'Phone', 'Email'),
                        (('Demo North', 'Engineer', 'Invented Contact', '202-555-0100', ''),))
    contact = replace(contact, extra_tables=(table,))
    initial = replace(initial, blocks=tuple(contact if b.key == contact.key else b for b in initial.blocks))
    editor = AppTest.from_string('''
from dataclasses import replace
import streamlit as st
from app.monthly_report_visual_ui import edit_contacts
from app.monthly_report_ui import _field
current = st.session_state.setdefault('rows_draft', st.session_state['initial'])
block = next(b for b in current.blocks if b.key == 'contact_matrix')
spec = next(b for s in current.sections for b in s.blocks if b.key == block.key)
updated = edit_contacts(current, spec, block, 'rows', {}, _field, show_preview=False)
st.session_state['rows_draft'] = replace(current, blocks=tuple(updated if b.key == updated.key else b for b in current.blocks))
''')
    editor.session_state['initial'] = initial
    editor.run()
    button(editor, 'Edit contact').click().run()
    next(w for w in editor.text_input if w.label == 'Phone').set_value('202-555-0199')
    button(editor, 'Close editing').click().run()
    assert not editor.exception
    # Mixed-content replacement is deliberately ineligible. Explicitly remove
    # its old picture through the ordinary report editor, retaining the table.
    if any(b.label == 'View or change pictures' for b in editor.button):
        button(editor, 'View or change pictures').click().run()
    button(editor, 'Remove this picture').click().run()
    assert not editor.exception
    edited = editor.session_state['rows_draft']
    contact = next(b for b in edited.blocks if b.key == 'contact_matrix')
    assert contact.extra_tables[0].rows == (('Demo North', 'Engineer', 'Invented Contact', '202-555-0199', ''),)
    from app.monthly_report_docx import _build_docx
    from io import BytesIO
    from docx import Document

    def contact_cells(raw):
        document = Document(BytesIO(raw))
        matches = [table for table in document.tables
                   if table.rows and tuple(c.text for c in table.rows[0].cells)
                   == ('Facility', 'Role', 'Name', 'Phone', 'Email')]
        assert len(matches) == 1
        return tuple(tuple(c.text for c in row.cells) for row in matches[0].rows)

    expected = (('Facility', 'Role', 'Name', 'Phone', 'Email'),
                ('Demo North', 'Engineer', 'Invented Contact', '202-555-0199', ''))
    assert contact_cells(_build_docx(edited)) == expected
    library.save_snapshot(edited, expected_revision=1, entered_editor='Synthetic Reviewer')
    replay = repeat_saved_start()
    route(replay)
    assert not any(b.label == 'Use incoming facility contact page' for b in replay.button)
    for label in LABELS[:3]:
        button(replay, 'Use incoming ' + label).click().run()
    button(replay, CONTINUE).click().run()
    assert not replay.error, [e.value for e in replay.error]
    delivered = library.load_imported_draft(initial.profile.contract, initial.profile.key)
    actual = next(b for b in delivered.blocks if b.key == 'contact_matrix')
    assert actual.extra_tables == contact.extra_tables
    assert next(b for b in delivered.blocks if b.key == 'activity_summary').text == manual
    for slot in SLOTS[:3]:
        assert next(b for b in delivered.blocks if b.key == slot).asset_hashes != next(b for b in initial.blocks if b.key == slot).asset_hashes
    assert library.load_snapshot(initial.profile.contract, initial.profile.key, initial.period).draft == edited
    assert contact_cells(_build_docx(
        delivered,
        asset_loader=lambda ref: library.read_asset(delivered.profile.contract, delivered.profile.key, ref))) == expected


def test_real_native_table_contact_edit_survives_three_replacements_and_generates(monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest
    from app.monthly_report_model import ReportTable
    from tests.test_monthly_report_starting_replay_edits import repeat_saved_start
    from tests.test_monthly_report_four_slot_recovery import route
    from tests.test_monthly_report_start_import import save_start
    from io import BytesIO
    from scripts.qa_four_slot_native_contacts import build_native_contact_sources
    from tests.test_monthly_report_start_import import start_app
    from app import monthly_report_section_ui as ui
    first, second = build_native_contact_sources(tmp_path / 'native-sources')
    raw = (first.read_bytes(), second.read_bytes())
    app = start_app(monkeypatch, tmp_path, first)
    route(app)
    initial = save_start(app)
    manual = 'TEST ONLY - retained manual September inspection.'
    # Monthly activity starts fresh at import; manual September work is
    # added in the editor and saved in the snapshot.
    from app.monthly_report_model import ResolvedBlock
    blocks = tuple(replace(b, text=manual) if b.key == 'activity_summary' else b for b in initial.blocks)
    if not any(b.key == 'activity_summary' for b in blocks):
        blocks = (*blocks, ResolvedBlock('activity_summary', 'This month', text=manual))
    initial = replace(initial, blocks=blocks)
    library.save_snapshot(initial, expected_revision=0, entered_editor='Synthetic Reviewer')
    real = ui.st.file_uploader
    def upload(label, *args, **kwargs):
        if label != 'Starting report':
            return real(label, *args, **kwargs)
        result = BytesIO(second.read_bytes())
        result.name, result.size = 'same-filename.docx', len(result.getvalue())
        return result
    monkeypatch.setattr(ui.st, 'file_uploader', upload)
    editor = AppTest.from_string('''
from dataclasses import replace
import streamlit as st
from app.monthly_report_visual_ui import edit_contacts
from app.monthly_report_ui import _field
current = st.session_state.setdefault('rows_draft', st.session_state['initial'])
block = next(b for b in current.blocks if b.key == 'contact_matrix')
spec = next(b for s in current.sections for b in s.blocks if b.key == block.key)
updated = edit_contacts(current, spec, block, 'rows', {}, _field, show_preview=False)
st.session_state['rows_draft'] = replace(current, blocks=tuple(updated if b.key == updated.key else b for b in current.blocks))
''')
    editor.session_state['initial'] = initial
    editor.run()
    button(editor, 'Edit contact').click().run()
    next(w for w in editor.text_input if w.label == 'Phone').set_value('202-555-0199')
    button(editor, 'Close editing').click().run()
    assert not editor.exception
    # Mixed-content replacement is deliberately ineligible. Explicitly remove
    # its old picture through the ordinary report editor, retaining the table.
    if any(b.label == 'View or change pictures' for b in editor.button):
        button(editor, 'View or change pictures').click().run()
    button(editor, 'Remove this picture').click().run()
    assert not editor.exception
    edited = editor.session_state['rows_draft']
    contact = next(b for b in edited.blocks if b.key == 'contact_matrix')
    assert contact.extra_tables[0].rows == (('Demo North', 'TEST Engineer', 'Invented Contact', '202-555-0199', 'test@example.invalid'),)
    from app.monthly_report_docx import _build_docx
    from app.monthly_report_native_layout import NativeLayoutError
    _build_docx(edited, asset_loader=lambda ref: library.read_asset(edited.profile.contract, edited.profile.key, ref))
    library.save_snapshot(edited, expected_revision=1, entered_editor='Synthetic Reviewer')
    replay = repeat_saved_start()
    route(replay)
    assert not any(b.label == 'Use incoming facility contact page' for b in replay.button)
    for label in LABELS[:3]:
        button(replay, 'Use incoming ' + label).click().run()
    button(replay, CONTINUE).click().run()
    assert not replay.error, [e.value for e in replay.error]
    delivered = library.load_imported_draft(initial.profile.contract, initial.profile.key)
    actual = next(b for b in delivered.blocks if b.key == 'contact_matrix')
    assert actual.extra_tables[0] == contact.extra_tables[0]
    assert len(actual.extra_tables) == 2
    assert next(b for b in delivered.blocks if b.key == 'activity_summary').text == manual
    for slot in SLOTS[:3]:
        assert next(b for b in delivered.blocks if b.key == slot).asset_hashes != next(b for b in initial.blocks if b.key == slot).asset_hashes
    assert library.load_snapshot(initial.profile.contract, initial.profile.key, initial.period).draft == edited
    from docx import Document
    from io import BytesIO
    generated = _build_docx(delivered, asset_loader=lambda ref: library.read_asset(delivered.profile.contract, delivered.profile.key, ref))
    document = Document(BytesIO(generated))
    assert tuple(c.text for c in document.tables[0].rows[1].cells) == contact.extra_tables[0].rows[0]
    assert len(document.tables) == 2  # Independent B table is retained, not collapsed.
    assert (first.read_bytes(), second.read_bytes()) == raw


@pytest.mark.parametrize('label', LABELS)
def test_each_keep_after_all_choices_cancels_the_whole_staged_replacement(combined, label):
    app, initial, *_ = combined
    before = manifest(initial).read_bytes()
    stage_all(app)
    button(app, 'Keep current ' + label + ' and return to review').click().run()
    assert not app.exception and button(app, CONTINUE).disabled
    assert manifest(initial).read_bytes() == before
    assert all(not value for key, value in app.session_state.filtered_state.items()
               if key.endswith('_image_replacements'))


def test_native_contact_generator_refuses_overwrite(tmp_path):
    from scripts.qa_four_slot_native_contacts import build_native_contact_sources
    paths = build_native_contact_sources(tmp_path)
    before = [p.read_bytes() for p in paths]
    with pytest.raises(FileExistsError):
        build_native_contact_sources(tmp_path)
    assert [p.read_bytes() for p in paths] == before
