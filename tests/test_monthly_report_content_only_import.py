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
    button = next(b for b in app.button if b.label == "Continue to this month’s updates")
    assert not button.disabled, [e.value for e in app.error] + [i.value for i in app.info]
    button.click().run()
    assert not app.exception
    assert not any("pin" in e.value.lower() for e in app.error), [e.value for e in app.error]
    assert not app.error, [e.value for e in app.error]
    saved = library.load_profile(profile.contract, profile.key)
    assert saved.profile.imported_from == "", "the saved design must not be rebound to the upload"
    loaded = library.load_imported_draft(profile.contract, profile.key)
    assert loaded is not None and loaded.profile.imported_from == ""
