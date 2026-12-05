"""Combined local UI acceptance, not hosted/native-output certification."""
from dataclasses import replace
from io import BytesIO

import pytest

from app import monthly_report_library as library
from app import monthly_report_section_ui as ui
from app.monthly_report_asset_review import pending_asset_indexes
from scripts.qa_four_slot_recovery_fixture import build_sources, SLOTS, LABELS
from tests.test_monthly_report_start_import import start_app, save_start, PERIOD
from tests.test_monthly_report_starting_replay_edits import repeat_saved_start

CONTINUE = 'Continue to this month’s updates'


def button(app, label):
    return next(item for item in app.button if item.label == label)


def route(app):
    for index, slot in enumerate(SLOTS):
        [r for r in app.radio if r.label == 'Use this picture'][index].set_value(slot).run()
    assert not app.exception


@pytest.fixture
def combined(monkeypatch, tmp_path):
    first, second = build_sources(tmp_path / 'sources')
    app = start_app(monkeypatch, tmp_path, first)
    route(app)
    initial = save_start(app)
    manual = 'TEST ONLY - retained manual September inspection.'
    # Monthly activity starts fresh at import; the operator's manual
    # September work is added in the editor and saved in the snapshot.
    from app.monthly_report_model import ResolvedBlock
    blocks = tuple(replace(block, text=manual) if block.key == 'activity_summary' else block
                   for block in initial.blocks)
    if not any(block.key == 'activity_summary' for block in blocks):
        blocks = (*blocks, ResolvedBlock('activity_summary', 'This month', text=manual))
    initial = replace(initial, blocks=blocks)
    library.save_snapshot(initial, expected_revision=0, entered_editor='Synthetic Reviewer')
    real = ui.st.file_uploader
    def upload(label, *args, **kwargs):
        if label != 'Starting report':
            return real(label, *args, **kwargs)
        incoming = BytesIO(second.read_bytes())
        incoming.name, incoming.size = 'same-filename.docx', len(incoming.getvalue())
        return incoming
    monkeypatch.setattr(ui.st, 'file_uploader', upload)
    app = repeat_saved_start()
    route(app)
    return app, initial, manual, first, second


def test_all_four_explicit_choices_required_then_new_session_replay(combined):
    app, initial, manual, first, second = combined
    source_bytes = (first.read_bytes(), second.read_bytes())
    before = library.load_snapshot(initial.profile.contract, initial.profile.key, PERIOD)
    assert button(app, CONTINUE).disabled
    for label in LABELS:
        button(app, 'Keep current ' + label + ' and return to review').click().run()
        assert not app.exception and button(app, CONTINUE).disabled
        assert library.load_snapshot(initial.profile.contract, initial.profile.key, PERIOD) == before
    for index, label in enumerate(LABELS):
        retry = [b for b in app.button if b.label == 'Retry report page comparison']
        if retry:
            retry[0].click().run()
        button(app, 'Use incoming ' + label).click().run()
        assert not app.exception
        assert button(app, CONTINUE).disabled == (index < 3)
        assert library.load_snapshot(initial.profile.contract, initial.profile.key, PERIOD) == before
    saved = save_start(app)
    for slot in SLOTS:
        new = next(b for b in saved.blocks if b.key == slot)
        old = next(b for b in initial.blocks if b.key == slot)
        assert len(new.asset_hashes) == 1 and new.asset_hashes != old.asset_hashes
        assert pending_asset_indexes(new) == (0,)
    assert next(b for b in saved.blocks if b.key == 'activity_summary').text == manual
    assert library.load_snapshot(initial.profile.contract, initial.profile.key, PERIOD) == before
    reopened = repeat_saved_start()
    # The original contains ambiguous unlabeled pictures. Explicit routing is
    # required again, not a claim that unreviewed roles persisted automatically.
    assert button(reopened, CONTINUE).disabled
    route(reopened)
    assert not any(b.label.startswith('Use incoming ') for b in reopened.button)
    replayed = save_start(reopened)
    assert replayed.blocks == saved.blocks
    assert (first.read_bytes(), second.read_bytes()) == source_bytes


def test_source_fixture_refuses_overwrite(tmp_path):
    paths = build_sources(tmp_path)
    before = [path.read_bytes() for path in paths]
    with pytest.raises(FileExistsError):
        build_sources(tmp_path)
    assert [path.read_bytes() for path in paths] == before
