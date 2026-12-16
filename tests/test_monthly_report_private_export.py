from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest

from app import monthly_report_library as library
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles
from app.monthly_report_private_export import export_reviewed_snapshot, prepare_private_export, render_candidate, render_private_export


@pytest.fixture
def case(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[0]
    period = ReportPeriod(2026, 9)
    draft = replace(synthetic_draft(profile, period), prepared_by='Synthetic Operator')
    saved = library.save_snapshot(draft, expected_revision=0, entered_editor='Synthetic Operator')
    return tmp_path, draft, saved


def file_snapshot(root):
    return {p.relative_to(root): sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file()}


def test_real_private_export_does_not_write_shared_files(case, monkeypatch):
    root, draft, saved = case
    before = file_snapshot(root)
    def forbidden(*args, **kwargs):
        raise AssertionError('private export attempted shared write')
    monkeypatch.setattr(library, '_atomic_write', forbidden)
    monkeypatch.setattr(library, 'save_snapshot', forbidden)
    monkeypatch.setattr(library, 'save_report_setup', forbidden)
    actual = export_reviewed_snapshot(draft, saved, owner='isolated-visitor',
                                      acknowledged_fingerprint=saved.draft.fingerprint)
    assert actual.fingerprint == saved.draft.fingerprint
    after = file_snapshot(root)
    # The existing bounded renderer uses lock-only coordination in its
    # scratch directory. No content-bearing shared files may be changed.
    lock_only = {'monthly_reports/render-jobs/.conversion-lock',
                 'monthly_reports/render-jobs/.conversion-mode.lock',
                 'monthly_reports/render-jobs/.office-janitor.lock'}
    assert all(p.as_posix() in lock_only and digest == sha256(b'').hexdigest()
               for p, digest in after.items() if p not in before)
    assert {p: after[p] for p in before} == before
    assert actual.pdf.startswith(b'%PDF-')
    with ZipFile(BytesIO(actual.docx)) as z:
        assert z.testzip() is None


def test_export_refuses_foreign_scope_and_unready_history(case):
    _, draft, saved = case
    for other in (replace(draft, period=ReportPeriod(2026, 10)),
                  replace(draft, prepared_by=''),
                  replace(draft, profile=replace(draft.profile, key='different-synthetic-scope'))):
        with pytest.raises(ValueError, match='saved version belongs|available version'):
            export_reviewed_snapshot(other, saved, owner='isolated-visitor')


def test_export_rechecks_the_selected_immutable_version_before_and_after_render(case, monkeypatch):
    from types import SimpleNamespace
    from app import monthly_report_private_export as private

    _, draft, saved = case
    forged = replace(saved, draft=replace(saved.draft, prepared_by='Different author'))
    with pytest.raises(ValueError, match='saved version changed'):
        export_reviewed_snapshot(draft, forged, owner='isolated-visitor')

    history = (library._profile_path(draft.profile.contract, draft.profile.key, snapshots=True)
               / 'history' / f'{draft.period.key}-{saved.revision:08d}.json')

    def remove_version(*args, **kwargs):
        history.unlink()  # Simulate another session retiring or damaging the selected version.
        return SimpleNamespace(fingerprint=saved.draft.fingerprint)

    monkeypatch.setattr(private, 'generate_report', remove_version)
    with pytest.raises(ValueError, match='saved version is unavailable'):
        export_reviewed_snapshot(draft, saved, owner='isolated-visitor',
                                 acknowledged_fingerprint=saved.draft.fingerprint)


def test_saved_export_uses_reviewed_render_projection_without_changing_saved_version(case):
    root, draft, saved = case
    changed = replace(draft, blocks=(replace(draft.blocks[0], text=draft.blocks[0].text + '\nInsert image\n'),
                                    *draft.blocks[1:]))
    saved = library.save_snapshot(changed, expected_revision=saved.revision, entered_editor='Synthetic Operator')
    candidate = render_candidate(saved.draft)
    assert candidate.fingerprint != saved.draft.fingerprint
    before = file_snapshot(root)
    package = export_reviewed_snapshot(draft, saved, owner='isolated-visitor',
                                       acknowledged_fingerprint=candidate.fingerprint)
    assert package.fingerprint == candidate.fingerprint and package.pdf
    assert library.load_snapshot(draft.profile.contract, draft.profile.key, draft.period) == saved
    assert {path: file_snapshot(root)[path] for path in before} == before


def test_late_fragment_cannot_reactivate_previous_selection(case):
    _, draft, saved = case
    from types import SimpleNamespace
    st = SimpleNamespace(session_state={})
    history1 = prepare_private_export(st, draft, saved, 'history')
    history2 = prepare_private_export(st, draft, replace(saved, revision=saved.revision + 1), 'history')
    assert history1 != history2
    render_private_export(st, draft, saved, history1)
    assert st.session_state['_monthly_private_export_active'] == history2


def test_private_export_cannot_publish_after_selection_changes_mid_generation(case, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from app import monthly_report_output_ui as output
    from app import monthly_report_private_export as private

    _, draft, saved = case
    active = ('old-prefix', 'old-owner', (private.scope(draft), saved.revision, draft.fingerprint))
    newer = ('new-prefix', 'new-owner', ('different-selection',))
    st = SimpleNamespace(session_state={'_monthly_private_export_active': active},
                         expander=lambda *args, **kwargs: nullcontext(),
                         caption=lambda *args: None, button=lambda *args, **kwargs: True,
                         error=lambda *args: pytest.fail('Unexpected private export error'))
    monkeypatch.setattr(private, 'preflight', lambda _: ())
    monkeypatch.setattr(private, 'render_candidate', lambda value: value)
    monkeypatch.setattr(private, '_retire', lambda ui, active, **kwargs: None)
    def changed_selection(*args, **kwargs):
        st.session_state['_monthly_private_export_active'] = newer
        return SimpleNamespace(fingerprint=draft.fingerprint)
    monkeypatch.setattr(private, 'export_reviewed_snapshot', changed_selection)
    published = []
    monkeypatch.setattr(output, 'replace_current_session_pdf_package', lambda *args: published.append(args))
    private.render_private_export(st, draft, saved, active)
    assert st.session_state['_monthly_private_export_active'] == newer
    assert not published


def test_retiring_old_saved_export_does_not_retire_new_selection(monkeypatch):
    from types import SimpleNamespace
    from app import monthly_report_output_ui as output
    from app.monthly_report_private_export import _retire
    old = ('old-prefix', 'old-owner', ('old',))
    newer = ('new-prefix', 'new-owner', ('new',))
    st = SimpleNamespace(session_state={'_monthly_private_export_active': newer,
                                        'new-prefix_package': 'new-package'})
    monkeypatch.setattr(output, 'discard_current_session_pdf_preview', lambda *args: None)
    _retire(st, old)
    assert st.session_state['_monthly_private_export_active'] == newer
    assert st.session_state['new-prefix_package'] == 'new-package'


def test_real_history_controls_generate_without_saving(case):
    from streamlit.testing.v1 import AppTest
    root, draft, saved = case
    def app():
        import streamlit as st
        from app import monthly_report_library as library
        from app.monthly_report_history_ui import render_snapshot_history
        from app.monthly_report_model import ReportPeriod, synthetic_profiles
        profile = synthetic_profiles()[0]
        period = ReportPeriod(2026, 9)
        saved = library.load_snapshot(profile.contract, profile.key, period)
        render_snapshot_history(saved.draft, 'private-history', {}, saved)
    at = AppTest.from_function(app, default_timeout=25).run()
    next(w for w in at.selectbox if w.label == 'Inspect a saved version').set_value(1).run()
    assert not at.exception
    for warning in at.checkbox:
        if warning.label.startswith('I checked these warnings'):
            warning.check().run()
    next(w for w in at.button if w.label == 'Create private Word and PDF').click().run()
    assert not at.exception
    assert not at.error
    assert library.load_snapshot(draft.profile.contract, draft.profile.key, draft.period) == saved
    assert len(at.get('download_button')) == 2


def test_history_controls_export_render_projection_of_saved_version(case):
    from streamlit.testing.v1 import AppTest
    _, draft, saved = case
    changed = replace(draft, blocks=(replace(draft.blocks[0], text=draft.blocks[0].text + '\nInsert image\n'),
                                    *draft.blocks[1:]))
    saved = library.save_snapshot(changed, expected_revision=saved.revision, entered_editor='Synthetic Operator')
    def app():
        import streamlit as st
        from app import monthly_report_library as library
        from app.monthly_report_history_ui import render_snapshot_history
        from app.monthly_report_model import ReportPeriod, synthetic_profiles
        profile = synthetic_profiles()[0]
        period = ReportPeriod(2026, 9)
        version = library.load_snapshot(profile.contract, profile.key, period)
        render_snapshot_history(version.draft, 'private-history-projection', {}, version)
    at = AppTest.from_function(app, default_timeout=25).run()
    next(w for w in at.selectbox if w.label == 'Inspect a saved version').set_value(saved.revision).run()
    for warning in at.checkbox:
        if warning.label.startswith('I checked these warnings'):
            warning.check().run()
    next(w for w in at.button if w.label == 'Create private Word and PDF').click().run()
    assert not at.exception and not at.error
    assert len(at.get('download_button')) == 2
    assert library.load_snapshot(draft.profile.contract, draft.profile.key, draft.period) == saved
