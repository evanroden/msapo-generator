"""An upload into an unpinned saved design contributes content only."""
from dataclasses import replace

from app import monthly_report_library as library
from test_monthly_report_native_art_review import sample  # noqa: F401


def test_unpinned_design_imports_content_without_rebinding_design(sample, monkeypatch):
    from io import BytesIO
    from streamlit.testing.v1 import AppTest
    from app import monthly_report_section_ui as ui
    path, view, profile, period, inventory, receipt = sample
    unpinned = replace(profile, imported_from="")
    library.save_profile(unpinned, expected_revision=0, actor="Synthetic Operator", confirmed=True)
    upload = BytesIO(path.read_bytes()); upload.name = "synthetic.docx"; upload.size = len(upload.getvalue())
    real = ui.st.file_uploader
    monkeypatch.setattr(ui.st, "file_uploader", lambda label, *a, **k: upload if label == "Starting report" else real(label, *a, **k))
    app = AppTest.from_string(f'''
from pathlib import Path
from dataclasses import replace
from test_monthly_report_native_art_review import setup
from app import monthly_report_library as library
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_ui import _field
path, view, profile, period, inventory, _ = setup(Path({str(path)!r}))
state = library.load_profile(profile.contract, profile.key)
render_section_setup(profile.contract, period, 'Synthetic Operator', _field, state=state, identity=state.profile)
''', default_timeout=60).run()
    assert not app.exception, app.exception
    assert not any("_section_plans" in k and "_view_" in k for k in app.session_state.filtered_state)
    # The sample cover holds unreadable pictures: the cover starts on the saved design.
    assert [r.value for r in app.radio] == ["Keep and review"], [r.value for r in app.radio]
    before = {b.key: b for b in (library.load_snapshot(profile.contract, profile.key, period) or
                                 type("S", (), {"blocks": ()})()).blocks if b.key.startswith("cover")}
    button = next(b for b in app.button if b.label == "Continue to this month’s updates")
    assert not button.disabled, [e.value for e in app.error] + [i.value for i in app.info]
    button.click().run()
    assert not app.exception
    assert not any("pin" in e.value.lower() for e in app.error), [e.value for e in app.error]
    assert not app.error, [e.value for e in app.error]
    saved = library.load_profile(profile.contract, profile.key)
    assert saved.profile.imported_from == "", "the saved design must not be rebound to the upload"
    loaded = library.load_imported_draft(profile.contract, profile.key)
    # The cover photograph is copied from the upload (nothing existed before the import).
    assert not before, before
    photo = next(b for b in loaded.blocks if b.key == "cover_photo")
    assert len(photo.asset_hashes) == 1
    assert loaded is not None and loaded.profile.imported_from == ""
    after = {b.key: b for b in loaded.blocks if b.key.startswith("cover")}
    assert all(after.get(key) == block for key, block in before.items()), "saved cover design must be untouched"
    assert "Synthetic completed inspection." in next(b.text for b in loaded.blocks if b.key == "activity_summary")


def test_pinned_design_still_imports_through_the_source_view(sample, monkeypatch):
    from io import BytesIO
    from streamlit.testing.v1 import AppTest
    from app import monthly_report_section_ui as ui
    path, view, profile, period, inventory, receipt = sample
    from test_monthly_report_native_art_lifecycle import save_sample
    save_sample(sample)
    assert profile.imported_from == view.original_inspection.sha256
    upload = BytesIO(path.read_bytes()); upload.name = "synthetic.docx"; upload.size = len(upload.getvalue())
    real = ui.st.file_uploader
    monkeypatch.setattr(ui.st, "file_uploader", lambda label, *a, **k: upload if label == "Starting report" else real(label, *a, **k))
    app = AppTest.from_string(f'''
from pathlib import Path
from test_monthly_report_native_art_review import setup
from app import monthly_report_library as library
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_ui import _field
path, view, profile, period, inventory, _ = setup(Path({str(path)!r}))
state = library.load_profile(profile.contract, profile.key)
render_section_setup(profile.contract, period, 'Synthetic Operator', _field, state=state, identity=state.profile)
''', default_timeout=60).run()
    assert not app.exception, app.exception
    # Pinned design: the source-view path keeps its view-scoped review key.
    assert any("_section_plans" in k and "_view_" in k for k in app.session_state.filtered_state)
