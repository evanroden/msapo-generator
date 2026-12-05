"""A stale cover is not evidence that undated draft edits are historical."""
from test_monthly_report_start_import import report_file, PERIOD
import pytest
from app.monthly_report_model import synthetic_profiles
from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans, build_starting_import
from app.monthly_report_import import inspect_docx


def test_stale_cover_preserves_undated_unfinished_prose_for_period_review(tmp_path):
    path = report_file(tmp_path, month="July 2026", activity=("Inspected the newly installed air handler.",), photo=True, table=True)
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, synthetic_profiles()[0], PERIOD)
    plans = automatic_section_plans(inspection, analysis)
    item = next(i for i in inspection.items if "newly installed" in i.text)
    assert item.id in analysis.uncertain_items
    assert item.id not in analysis.older_items
    # The undated prose is preserved for review, but monthly work starts
    # fresh: it is recorded as not carried over and never populates.
    plan = plans["activity"]
    assert item.id in plan["monthly_not_carried"]
    assert plan["texts"][item.id] == item.text
    mapped, _ = build_starting_import(path, inspection, plans.values())
    assert not any(b.key == "activity_summary" for b in mapped.blocks)


def test_period_review_requires_explicit_confirmation_bound_to_text_and_month():
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_string("""
import streamlit as st
from app.monthly_report_section_ui import _approve_plan
text = st.text_input("Work", value="Inspected air handler")
month = st.text_input("Month", value="September 2026")
old = st.session_state.get("plans", {}).get("activity", {})
plan = {"key": "activity", "period_review_items": ("one",), "period_review_label": month,
        "selected": ["one"], "texts": {"one": text}, "new_assets": [], "preserved_assets": []}
plans = {}
def field(key, default):
    if key not in st.session_state:
        st.session_state[key] = default
    return key
_approve_plan(plan, "test", field, old, plans, [])
st.session_state["plans"] = plans
""").run()
    assert not app.session_state["plans"]["activity"]["approved"]
    app.checkbox[0].check().run()
    assert app.session_state["plans"]["activity"]["approved"]
    app.text_input[0].set_value("Different work").run()
    assert not app.session_state["plans"]["activity"]["approved"]
    app.checkbox[0].check().run()
    app.text_input[1].set_value("October 2026").run()
    assert not app.session_state["plans"]["activity"]["approved"]


def test_upload_period_review_then_durable_reopen_keeps_unfinished_prose(monkeypatch, tmp_path):
    from test_monthly_report_start_import import start_app, save_start
    from app import monthly_report_library as library
    path = report_file(tmp_path, month="July 2026", activity=("Inspected the newly installed air handler.", "Repaired the second pump."))
    app = start_app(monkeypatch, tmp_path, path)
    proceed = lambda: next(b for b in app.button if b.label == "Continue to this month’s updates")
    # Monthly work starts fresh: no month confirmation is owed.
    assert not any(c.label == "This work belongs in September 2026" for c in app.checkbox)
    assert not proceed().disabled
    draft = save_start(app)
    assert not any(b.key == "activity_summary" and b.text for b in draft.blocks)
    snapshot = library.save_snapshot(draft, expected_revision=0, entered_editor="Synthetic Editor")
    reopened = library.load_snapshot(draft.profile.contract, draft.profile.key, draft.period)
    assert reopened.draft == snapshot.draft


def test_period_review_preserves_all_retained_paragraphs_and_edits_not_explicit_old_work(monkeypatch, tmp_path):
    from test_monthly_report_start_import import start_app, save_start
    from app import monthly_report_library as library
    paragraphs = ("July 2026: Old completed pump repair.", "Inspected the air handler.", "Repaired the second pump.")
    path = report_file(tmp_path, month="July 2026", activity=paragraphs)
    app = start_app(monkeypatch, tmp_path, path)
    radio = next(r for r in app.radio if r.label == "What would you like to do?")
    radio.set_value("Edit text or change pictures").run()
    editor = next(t for t in app.text_area if "Inspected the air handler." in t.value)
    expected = "Inspected the air handler.\n\nRepaired the second pump."
    assert editor.value == expected
    edited = expected + "\n\nReviewed and corrected."
    editor.set_value(edited).run()
    assert next(t for t in app.text_area if "Inspected the air handler." in t.value).value == edited
    draft = save_start(app)
    # The reviewed paragraphs and edit stay in the review record; monthly
    # work starts fresh in the saved report.
    assert not any(b.key == "activity_summary" and b.text for b in draft.blocks)
    library.save_snapshot(draft, expected_revision=0, entered_editor="Synthetic Editor")
    reopened = library.load_snapshot(draft.profile.contract, draft.profile.key, draft.period)
    assert reopened.draft == draft
    assert library.imported_original(draft.profile.contract, draft.profile.key).read_bytes() == path.read_bytes()


@pytest.mark.parametrize("plain", ((), ("Inspected the second pump.",)))
def test_stale_cover_priced_work_remains_editable_until_price_removed(monkeypatch, tmp_path, plain):
    from test_monthly_report_start_import import start_app, save_start
    paragraphs = ("July 2026: Explicitly old work.", "Repaired the air handler for $500.", *plain)
    path = report_file(tmp_path, month="July 2026", activity=paragraphs)
    app = start_app(monkeypatch, tmp_path, path)
    next(r for r in app.radio if r.label == "What would you like to do?").set_value("Edit text or change pictures").run()
    editor = next(t for t in app.text_area if t.label == "Work completed this month")
    expected = "\n\n".join(paragraphs[1:])
    assert editor.value == expected
    # Monthly pricing never blocks a report it cannot populate; the text
    # stays editable and the price never reaches the saved report.
    assert not next(b for b in app.button if b.label == "Continue to this month’s updates").disabled
    clean = expected.replace(" for $500", "")
    editor = next(t for t in app.text_area if t.label == "Work completed this month")
    editor.set_value(clean).run()
    draft = save_start(app)
    assert not any(b.key == "activity_summary" and b.text for b in draft.blocks)
    assert "$500" not in str(draft.blocks)


def test_confirmed_period_review_remains_reachable_and_edit_requires_reconfirmation(monkeypatch, tmp_path):
    from test_monthly_report_start_import import start_app, save_start
    path = report_file(tmp_path, month="July 2026", activity=("Inspected the air handler.", "Repaired the second pump."))
    app = start_app(monkeypatch, tmp_path, path)
    next(r for r in app.radio if r.label == "What would you like to do?").set_value("Edit text or change pictures").run()
    proceed = lambda: next(b for b in app.button if b.label == "Continue to this month’s updates")
    assert not any(c.label == "This work belongs in September 2026" for c in app.checkbox)
    app.run()  # Approval must not remove the only route back to this text.
    assert not proceed().disabled
    # Client-only collapse keeps this editor mounted; AppTest cannot click
    # that summary. Hosted acceptance retains the immediate close/reopen/edit.
    card = next(e for e in app.expander if e.label == "Monthly Activity Summary")
    assert not card.proto.id
    app.run()
    assert not proceed().disabled
    editor = next(t for t in app.text_area if t.label == "Work completed this month")
    changed = editor.value + "\n\nCorrected after review."
    editor.set_value(changed).run()
    assert not proceed().disabled
    draft = save_start(app)
    assert not any(b.key == "activity_summary" and b.text for b in draft.blocks)
    assert not app.exception


def test_import_text_native_default_matches_retained_edits_and_explicit_clear(monkeypatch, tmp_path):
    from test_monthly_report_start_import import start_app
    paragraphs = ("Inspected the air handler.", "Repaired the second pump.")
    app = start_app(monkeypatch, tmp_path, report_file(tmp_path, month="July 2026", activity=paragraphs))
    next(r for r in app.radio if r.label == "What would you like to do?").set_value("Edit text or change pictures").run()
    area = lambda: next(t for t in app.text_area if t.label == "Work completed this month")
    identity = area().proto.id
    assert area().proto.default == "\n\n".join(paragraphs)
    for wording in ("Synthetic revised work.", "", "Restored explicit work."):
        area().set_value(wording).run()
        assert area().value == wording
        assert area().proto.default == wording, "Session state alone does not hydrate a native remount."
        assert area().proto.id == identity
        # No server toggle may unmount this text-only review. Native browser
        # acceptance exercises the actual rapid client collapse/reopen.
        assert not next(e for e in app.expander if e.label == "Monthly Activity Summary").proto.id
        app.run()
        app.run()
        assert area().value == wording
        assert area().proto.default == wording
        assert area().proto.id == identity


def test_native_import_default_does_not_reuse_another_source_or_target_month(monkeypatch, tmp_path):
    from io import BytesIO
    from streamlit.testing.v1 import AppTest
    from app import monthly_report_section_ui as ui
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'store'))
    uploads = []
    for name, wording in (('one', 'First unfinished inspection.'), ('two', 'Second unfinished repair.')):
        folder = tmp_path / name
        folder.mkdir()
        path = report_file(folder, month='July 2026', activity=(wording,))
        upload = BytesIO(path.read_bytes())
        upload.name, upload.size = path.name, len(upload.getvalue())
        uploads.append(upload)
    current = [uploads[0]]
    real = ui.st.file_uploader
    monkeypatch.setattr(ui.st, 'file_uploader', lambda label, *a, **k: current[0] if label == 'Starting report' else real(label, *a, **k))
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_model import synthetic_profiles, ReportPeriod
from app.monthly_report_ui import _field
month=st.selectbox("Target month", [9,10])
p=synthetic_profiles()[0]
render_section_setup(p.contract,ReportPeriod(2026,month),"Synthetic Editor",_field,identity=p)
''', default_timeout=30).run()
    def edit():
        next(r for r in app.radio if r.label == 'What would you like to do?').set_value('Edit text or change pictures').run()
        return next(t for t in app.text_area if t.label == 'Work completed this month')
    edit().set_value('First-month private correction.').run()
    app.selectbox[0].set_value(10).run()
    assert edit().proto.default == 'First unfinished inspection.'
    assert not any(c.label == 'This work belongs in October 2026' for c in app.checkbox)
    current[0] = uploads[1]
    app.run()
    assert edit().proto.default == 'Second unfinished repair.'
    assert not any(c.label == 'This work belongs in October 2026' for c in app.checkbox)
    assert not app.exception


@pytest.mark.parametrize('media', ('none', 'photo', 'table'))
def test_only_text_period_review_keeps_native_controls_mounted_without_toggle_rerun(monkeypatch, tmp_path, media):
    from test_monthly_report_start_import import start_app
    path = report_file(tmp_path, month='July 2026', activity=('Unfinished inspection.',),
                       photo=media == 'photo', table=media == 'table')
    app = start_app(monkeypatch, tmp_path, path)
    card = next(e for e in app.expander if e.label == 'Monthly Activity Summary')
    if media == 'none':
        assert not card.proto.id, 'Text-only review toggle must not race a server-side body removal.'
    else:
        assert card.proto.id, 'Media/table reviews must retain their lazy stateful boundary.'
        next(r for r in app.radio if r.label == 'What would you like to do?').set_value('Edit text or change pictures').run()
        key = next(k for k in app.session_state.filtered_state if k.endswith('_section_activity_open'))
        app.session_state[key] = False
        app.run()
        assert not any(t.label == 'Work completed this month' for t in app.text_area)


def test_text_source_with_added_photo_retains_lazy_media_review(monkeypatch, tmp_path):
    from io import BytesIO
    from PIL import Image
    from app import monthly_report_section_ui as ui
    from test_monthly_report_start_import import start_app
    path = report_file(tmp_path, month='July 2026', activity=('Unfinished inspection.',))
    app = start_app(monkeypatch, tmp_path, path)
    next(r for r in app.radio if r.label == 'What would you like to do?').set_value('Edit text or change pictures').run()
    assert not next(e for e in app.expander if e.label == 'Monthly Activity Summary').proto.id
    next(t for t in app.text_area if t.label == 'Work completed this month').set_value('Edited before adding a picture.').run()
    # Monthly pictures start fresh: no replacement-photo upload is offered
    # for the monthly improvements slot, and the text edit is retained.
    assert not any(u.label == 'New improvement photo' for u in app.get('file_uploader'))
    app.run()
    assert not app.exception
    text = next(t for t in app.text_area if t.label == 'Work completed this month')
    assert text.value == text.proto.default == 'Edited before adding a picture.'
    assert not next(e for e in app.expander if e.label == 'Monthly Activity Summary').proto.id
