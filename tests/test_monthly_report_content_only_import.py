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
    seen = []
    from app import monthly_report_start_import as start
    real_plans = start.automatic_section_plans
    def spy(*a, **k):
        seen.append(k.get("native_design"))
        return real_plans(*a, **k)
    monkeypatch.setattr(start, "automatic_section_plans", spy)
    monkeypatch.setattr(ui, "automatic_section_plans", spy, raising=False)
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
    assert seen and all(seen), seen  # page art (dividers) stays with the saved design
    assert not app.error, [e.value for e in app.error]
    saved = library.load_profile(profile.contract, profile.key)
    assert saved.profile.imported_from == "", "the saved design must not be rebound to the upload"
    loaded = library.load_imported_draft(profile.contract, profile.key)
    # The cover photograph is copied from the upload (nothing existed before the import).
    assert not before, before
    photo = next(b for b in loaded.blocks if b.key == "cover_photo")
    assert len(photo.asset_hashes) == 1
    # Copying the photo is not its client-review approval: the unreviewed-image guard still applies.
    assert not photo.client_reviewed_fingerprint
    assert loaded is not None and loaded.profile.imported_from == ""
    # Page art (section dividers) belongs to the saved design, never to an upload.
    assert not [b.key for b in loaded.blocks if b.key.startswith("divider_") and b.asset_hashes]
    after = {b.key: b for b in loaded.blocks if b.key.startswith("cover")}
    assert all(after.get(key) == block for key, block in before.items()), "saved cover design must be untouched"
    # Monthly activity work starts fresh; content-only import carries the
    # standing cover photo, not last month's completed inspection.
    assert not any(b.key == "activity_summary" and "Synthetic completed inspection." in b.text
                   for b in loaded.blocks)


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


def test_guards_still_raise_without_the_left_behind_mark_and_pass_with_it(tmp_path):
    import pytest
    from app.monthly_report_import import inspect_docx
    from app.monthly_report_sections import build_section_import, section_reviews
    from test_cover_complex_object_recovery import _source
    path = _source(tmp_path, complex_cover=True)
    inspection = inspect_docx(path)
    cover = next(s for s in section_reviews(inspection) if s.key == "cover")
    assert any(i.kind == "unsupported" for i in cover.items)
    plan = {"key": "cover", "target": "cover", "approved": True, "omit": False, "selected": [], "unsupported_reviewed": True}
    sections = {s.key: s for s in section_reviews(inspection)}
    body = next(i for i in sections["activity"].items if i.kind == "text")
    body_plan = {"key": "activity", "target": "activity", "approved": True, "selected": [body.id], "texts": {body.id: "Synthetic body."}}
    with pytest.raises(ValueError, match="Unread cover artwork"):
        build_section_import(path, inspection, (plan, body_plan))
    # Without the mark the unassigned-picture guard also stays closed.
    from app.monthly_report_start_import import unresolved_cover_artwork
    assert unresolved_cover_artwork(cover.items)
    with pytest.raises(ValueError):
        build_section_import(path, inspection, (dict(plan, cover_art_left_behind=False), body_plan))
    # Only the explicit mark (set by the content-only cover card) lets the import continue.
    build_section_import(path, inspection, (dict(plan, cover_art_left_behind=True), body_plan))


def test_pinned_design_card_never_sets_the_left_behind_mark(sample, monkeypatch):
    from io import BytesIO
    from streamlit.testing.v1 import AppTest
    from app import monthly_report_section_ui as ui
    from test_monthly_report_native_art_lifecycle import save_sample
    path, view, profile, period, inventory, receipt = sample
    save_sample(sample)
    other = path.with_name("other.docx")
    from docx import Document
    doc = Document(path); doc.add_paragraph("Synthetic extra line."); doc.save(other)
    upload = BytesIO(other.read_bytes()); upload.name = "other.docx"; upload.size = len(upload.getvalue())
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
    plans = [v for k, v in app.session_state.filtered_state.items() if k.endswith("_section_plans")]
    assert all(not plan.get("cover_art_left_behind") for group in plans for plan in group.values())
