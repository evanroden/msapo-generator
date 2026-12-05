"""Starting-report picker: choices survive section changes; monthly work
never populates the new report — hard rule, not a default."""

from io import BytesIO

from docx import Document
from docx.shared import Inches

from app import monthly_report_section_ui as section_ui
from app.monthly_report_import import inspect_docx
from app.monthly_report_model import synthetic_profiles
from app.monthly_report_sections import build_section_import
from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans, build_starting_import
from test_cover_branding_contracts import photograph
from test_cover_import_task_ui import current
from test_monthly_report_start_import import PERIOD, report_file
from test_monthly_report_ui import monthly


def _plans(path):
    profile = synthetic_profiles()[0]
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, profile, PERIOD)
    return inspection, automatic_section_plans(inspection, analysis)


def test_monthly_content_is_never_selected_but_standing_is(tmp_path):
    path = report_file(tmp_path, activity=("September 2026 pump repair completed.",),
                       table=True, photo=True)
    inspection, plans = _plans(path)
    activity = plans["activity"]
    from app.monthly_report_sections import is_formatting
    monthly_ids = {item.id for item in inspection.items
                   if item.section == "activity" and item.kind in ("text", "table", "image")
                   and not is_formatting(item)}
    assert monthly_ids
    assert not monthly_ids.intersection(activity["selected"]), (
        "work-order/activity/progress-picture content must never be selected")
    assert monthly_ids.issubset(set(activity.get("monthly_not_carried", ()))), (
        "monthly items are recorded as not carried over")
    organization = plans["organization"]
    assert organization["selected"], "standing contact content keeps its default"


def test_default_build_populates_no_monthly_blocks(tmp_path):
    path = report_file(tmp_path, activity=("September 2026 pump repair completed.",),
                       table=True, photo=True)
    inspection, plans = _plans(path)
    assert all(plan["approved"] for plan in plans.values())
    mapped, _ = build_starting_import(path, inspection, plans.values())
    keys = {block.key for block in mapped.blocks}
    assert "activity_summary" not in keys
    assert "work_orders" not in keys
    assert "improvements" not in keys
    contact = next(b for b in mapped.blocks if b.key == "contact_matrix")
    assert contact.extra_tables and contact.extra_tables[0].rows


def test_all_monthly_starting_report_yields_valid_fresh_import(tmp_path):
    # No standing content is selected: the only populated source content is
    # monthly work. The build must still produce a valid fresh import (the
    # monthly sections start fresh) instead of tripping the
    # keep-at-least-one-section guard.
    path = report_file(tmp_path, contact=False,
                       activity=("September 2026 pump repair completed.",))
    inspection, plans = _plans(path)
    assert plans["activity"].get("monthly_not_carried")
    assert not any(plan.get("selected") for plan in plans.values())
    mapped, _ = build_starting_import(path, inspection, plans.values())
    assert not any(block.key == "activity_summary" and block.text
                   for block in mapped.blocks)


def test_forced_monthly_selection_still_populates_nothing(tmp_path):
    # Hard rule: even a plan that explicitly selects monthly items (a stale
    # plan, a programmatic caller) cannot make them populate.
    path = report_file(tmp_path, activity=("September 2026 pump repair completed.",),
                       table=True, photo=True)
    inspection, plans = _plans(path)
    activity = plans["activity"]
    not_carried = activity.get("monthly_not_carried", ())
    assert not_carried, "monthly items are recorded as not carried over"
    activity["selected"] = list(not_carried)
    mapped, _ = build_starting_import(path, inspection, plans.values())
    keys = {block.key for block in mapped.blocks}
    assert "activity_summary" not in keys
    assert "work_orders" not in keys
    assert "improvements" not in keys
    assert not any("pump repair" in block.text for block in mapped.blocks)
    contact = next(b for b in mapped.blocks if b.key == "contact_matrix")
    assert contact.extra_tables and contact.extra_tables[0].rows, "standing content still populates"


def test_forced_monthly_assets_still_populate_nothing(tmp_path):
    # Replacement uploads and preserved pages aimed at monthly slots are
    # dropped at build time too: monthly parts are filled fresh in the
    # monthly editors, never during import.
    from PIL import Image
    from app.monthly_report_docx import ReportImage

    path = report_file(tmp_path, activity=("September 2026 pump repair completed.",),
                       photo=True)
    inspection, plans = _plans(path)
    data = BytesIO()
    Image.new("RGB", (400, 300), "green").save(data, "PNG")
    plans["activity"]["new_assets"] = [("improvements", ReportImage(data.getvalue(), "png", 400, 300))]
    mapped, _ = build_section_import(path, inspection, list(plans.values()))
    assert not any(block.key == "improvements" for block in mapped.blocks)


def test_standing_period_review_still_blocks_until_confirmed(tmp_path):
    # Undated standing content in an older-cover report still needs its
    # reporting-month confirmation. Only monthly work is exempt, because it
    # never populates.
    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_heading(profile.facilities[0].title, 0)
    doc.add_paragraph("Monthly Report · July 2026")
    doc.add_heading("1 Organizational Chart", 1)
    doc.add_paragraph("The site office staffing note was updated in July 2026.")
    path = tmp_path / "standing-period.docx"
    doc.save(path)
    inspection, plans = _plans(path)
    organization = plans["organization"]
    assert organization.get("period_review_items"), "undated standing text needs period review"
    assert any("reporting month" in q for q in organization["questions"])
    assert organization["approved"] is False
    assert set(organization["period_review_items"]).intersection(organization["selected"]), (
        "the standing item stays selected pending confirmation")


def _stage_guided(monkeypatch, tmp_path):
    app = monthly(monkeypatch, tmp_path / "data")
    next(w for w in app.text_input if w.label == "Prepared by").set_value("Synthetic Reviewer").run()
    draft = current(app)
    doc = Document()
    doc.add_paragraph(draft.profile.facilities[0].title)
    doc.add_paragraph("August 2026")
    doc.add_picture(BytesIO(photograph()), width=Inches(5))
    doc.add_section()
    doc.add_heading("Monthly Activity Summary", 1)
    doc.add_paragraph("Synthetic fan inspection completed in September 2026 for $1,200.")
    doc.add_picture(BytesIO(photograph()), width=Inches(3))
    source = tmp_path / "source.docx"
    doc.save(source)
    upload = BytesIO(source.read_bytes())
    upload.name, upload.size = source.name, len(upload.getvalue())
    incoming = {"Starting report": upload}
    real_upload = section_ui.st.file_uploader

    def uploader(label, *args, **kwargs):
        native = real_upload(label, *args, **kwargs)
        return incoming.get(label, native)

    monkeypatch.setattr(section_ui.st, "file_uploader", uploader)
    app.run()
    assert not app.exception
    return app


def _activity_card(app):
    return [w for w in app.expander if w.label == "Monthly Activity Summary"]


def _activity_plan(app):
    plans = next(value for key, value in app.session_state.filtered_state.items()
                 if key.endswith("_section_plans") and isinstance(value, dict))
    return plans["activity"]


def test_picker_survives_approval_and_section_toggle(monkeypatch, tmp_path):
    app = _stage_guided(monkeypatch, tmp_path)
    assert _activity_card(app), "the activity review card renders"
    action = next(w for w in app.radio if w.label == "What would you like to do?")
    action.set_value("Leave this section out").run()
    assert not app.exception
    assert _activity_plan(app)["omit"] is True
    app.run()
    assert _activity_card(app), "approving a section must not delete its picker card"
    toggle = next(w for w in app.checkbox
                  if w.label == "Include Monthly Activity Summary in this report")
    toggle.uncheck().run()
    assert not app.exception
    assert _activity_card(app), "changing report sections must not delete the picker"
    assert _activity_plan(app)["omit"] is True, "the earlier choice is preserved"
    action = next(w for w in app.radio if w.label == "What would you like to do?")
    action.set_value("Keep and review").run()
    assert not app.exception
    assert _activity_plan(app)["omit"] is False, "the choice can still be changed back"


def test_monthly_content_offers_no_populate_choice_in_card(monkeypatch, tmp_path):
    app = _stage_guided(monkeypatch, tmp_path)
    assert _activity_card(app)
    # No opt-in exists: monthly text, table and pictures cannot be checked
    # into the new report from the picker.
    opt_ins = [w for w in app.checkbox if "starting report" in w.label.casefold()
               and "include" in w.label.casefold()]
    assert not opt_ins, "monthly content must not offer a populate choice"
    captions = [c.value for c in app.caption]
    assert any("starts fresh" in value for value in captions), (
        "the card makes clear monthly work starts fresh")
    plan = _activity_plan(app)
    monthly_ids = set(plan.get("monthly_not_carried", ()))
    assert monthly_ids and not monthly_ids.intersection(plan["selected"])


def test_monthly_picture_has_no_populate_choice_in_card(monkeypatch, tmp_path):
    app = _stage_guided(monkeypatch, tmp_path)
    assert _activity_card(app)
    radios = [w for w in app.radio if w.label == "Use this picture"]
    assert not radios, "monthly pictures offer no populate choice"
    captions = [c.value for c in app.caption]
    assert any("Monthly picture" in value and "starts fresh" in value for value in captions)
    plan = _activity_plan(app)
    assert not set(plan.get("monthly_not_carried", ())).intersection(plan["selected"])


def test_picker_choices_survive_section_toggle_round_trip(monkeypatch, tmp_path):
    app = _stage_guided(monkeypatch, tmp_path)
    action = next(w for w in app.radio if w.label == "What would you like to do?")
    action.set_value("Leave this section out").run()
    assert _activity_plan(app)["omit"] is True
    toggle = next(w for w in app.checkbox
                  if w.label == "Include Monthly Activity Summary in this report")
    toggle.uncheck().run()
    assert not app.exception
    assert _activity_card(app), "picker survives exclusion"
    assert _activity_plan(app)["omit"] is True
    toggle = next(w for w in app.checkbox
                  if w.label == "Include Monthly Activity Summary in this report")
    toggle.check().run()
    assert not app.exception
    assert _activity_card(app), "picker survives re-inclusion"
    assert _activity_plan(app)["omit"] is True, "re-including keeps the earlier choice"
    action = next(w for w in app.radio if w.label == "What would you like to do?")
    action.set_value("Keep and review").run()
    assert _activity_plan(app)["omit"] is False, "the choice can still be changed"


def test_replayed_review_preserves_operator_monthly_work(tmp_path):
    # A repeated Starting review never carries monthly blocks, so their
    # absence is not a deselection: the operator's own monthly work in
    # the report survives the replay untouched.
    from app.monthly_report_import import imported_draft
    from app.monthly_report_model import ResolvedBlock
    from app.monthly_report_start_replay import merge_starting_drafts
    path = report_file(tmp_path, activity=("September 2026 pump repair completed.",),
                       table=True, photo=True)
    inspection, plans = _plans(path)
    profile = synthetic_profiles()[0]
    mapped, _ = build_starting_import(path, inspection, plans.values())
    incoming = imported_draft(profile, PERIOD, "Synthetic Editor", mapped)
    operator = ResolvedBlock("activity_summary", "This month",
                             text="Operator's own September work.")
    from dataclasses import replace
    existing = replace(incoming, blocks=incoming.blocks + (operator,))
    previous = replace(existing, blocks=existing.blocks)
    merged = merge_starting_drafts(existing, incoming, previous)
    activity = next(b for b in merged.blocks if b.key == "activity_summary")
    assert activity.text == "Operator's own September work."
