"""Synthetic starting reports exercise the same single-upload inference path."""

from dataclasses import replace
from io import BytesIO

from docx import Document
from docx.shared import Inches
from PIL import Image
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library
from app.monthly_report_asset_review import pending_asset_indexes
from app.monthly_report_import import inspect_docx, imported_draft
from app.monthly_report_model import Facility, ReportPeriod, synthetic_profiles
from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans, build_starting_import, mentioned_periods


PERIOD = ReportPeriod(2026, 9)


def report_file(tmp_path, *, title=None, month="September 2026", activity=(), photo=False, contact=True, table=False):
    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_heading(title or profile.facilities[0].title, 0)
    doc.add_paragraph("Monthly Report · " + month)
    if contact:
        doc.add_heading("1 Organizational Chart", 1)
        grid = doc.add_table(rows=2, cols=2)
        for row, values in zip(grid.rows, (("Role", "Name"), ("Site lead", "Synthetic Contact"))):
            for cell, value in zip(row.cells, values):
                cell.text = value
    doc.add_heading("2 Monthly Activity Summary", 1)
    for text in activity:
        doc.add_paragraph(text)
    if table:
        grid = doc.add_table(rows=3, cols=2)
        for row, values in zip(grid.rows, (("Month", "PM count"), ("July 2026", "4"), ("August 2026", "8"))):
            for cell, value in zip(row.cells, values):
                cell.text = value
    if photo:
        data = BytesIO()
        Image.new("RGB", (400, 300), "navy").save(data, "PNG")
        doc.add_picture(BytesIO(data.getvalue()), width=Inches(4))
    path = tmp_path / "synthetic-start.docx"
    doc.save(path)
    return path


def build(path, profile=None, known=()):
    profile = profile or synthetic_profiles()[0]
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, profile, PERIOD, known)
    plans = automatic_section_plans(inspection, analysis)
    mapped, _ = build_starting_import(path, inspection, plans.values())
    return analysis, imported_draft(profile, PERIOD, "Synthetic Editor", mapped), plans


def force_monthly_selection(path, plans, profile=None):
    """Rebuild with monthly items force-selected; the hard rule must still
    keep every monthly block out of the new report."""
    profile = profile or synthetic_profiles()[0]
    for plan in plans.values():
        plan["selected"] = list(plan.get("selected", ())) + [
            identity for identity in plan.get("monthly_not_carried", ())
            if identity not in plan.get("selected", ())]
    inspection = inspect_docx(path)
    mapped, _ = build_starting_import(path, inspection, plans.values(), profile=profile, period=PERIOD)
    return imported_draft(profile, PERIOD, "Synthetic Editor", mapped)


def test_current_half_finished_report_recognizes_work_without_kind_question(tmp_path):
    path = report_file(tmp_path, activity=("September 2026 pump repair completed.", "Inspected the air handler."), photo=True)
    analysis, draft, plans = build(path)
    assert analysis.site_relation == "same" and analysis.source_period == (2026, 9)
    assert all(plan["approved"] for plan in plans.values())
    # Current work is recognized as current (no kind question) and recorded,
    # but monthly work starts fresh: it never populates the new report,
    # even when a plan force-selects it.
    assert plans["activity"].get("monthly_not_carried")
    assert not any(b.key in ("activity_summary", "improvements") for b in draft.blocks)
    draft = force_monthly_selection(path, plans)
    assert not any(b.key in ("activity_summary", "improvements") for b in draft.blocks)
    assert not any("pump repair" in b.text or "air handler" in b.text for b in draft.blocks)
    assert next(b for b in draft.blocks if b.key == "contact_matrix").extra_tables[0].rows


def test_earlier_report_keeps_standing_contacts_and_never_carries_monthly(tmp_path):
    path = report_file(tmp_path, month="July 2026", activity=("July 2026: Repaired the pump.",), photo=True, table=True)
    analysis, draft, plans = build(path)
    assert analysis.source_period == (2026, 7) and analysis.older_items
    assert not any(b.key == "activity_summary" for b in draft.blocks)
    # Standing contacts populate; the monthly picture and work-order ledger
    # never roll forward, even when force-selected.
    assert next(b for b in draft.blocks if b.key == "contact_matrix").extra_tables[0].rows
    assert not any(b.key in ("improvements", "work_orders") for b in draft.blocks)
    draft = force_monthly_selection(path, plans)
    assert not any(b.key in ("activity_summary", "improvements", "work_orders") for b in draft.blocks)
    assert not any(b.asset_hashes for b in draft.blocks)
    # The monthly items stay recorded against the retained original.
    assert plans["activity"].get("monthly_not_carried")
    assert "July 2026: Repaired the pump." in " ".join(i.text for i in inspect_docx(path).items)


def test_stale_cover_does_not_discard_current_work_recognition(tmp_path):
    path = report_file(tmp_path, month="July 2026", activity=("September 2026 repair completed.", "Undated new work.", "July 2026 old monthly update."), photo=True)
    analysis, draft, plans = build(path)
    assert analysis.current_items and analysis.older_items
    # Current and undated work is recognized (recorded as monthly content of
    # the starting report) while July prose is older narrative; neither
    # populates the new report.
    recorded = " ".join(plans["activity"].get("texts", {}).values())
    assert "September 2026" in recorded and "Undated new work" in recorded
    assert "July 2026 old" not in recorded
    assert not any(b.key == "activity_summary" for b in draft.blocks)
    draft = force_monthly_selection(path, plans)
    assert not any(b.key in ("activity_summary", "improvements") for b in draft.blocks)


def test_different_site_from_same_contract_reuses_schema_without_its_contacts_photos_or_work(tmp_path):
    north, south = synthetic_profiles()[1].facilities
    path = report_file(tmp_path, title=south.title, activity=("September 2026 South work",), photo=True, table=True)
    profile = synthetic_profiles()[0]
    analysis, draft, plans = build(path, profile, (north, south))
    assert analysis.site_relation == "other"
    assert draft.profile.facilities == (north,)
    assert not any(b.text or b.rows or b.asset_hashes or any(t.rows for t in b.extra_tables) for b in draft.blocks)
    assert next(b for b in draft.blocks if b.key == "contact_matrix").extra_tables[0].columns == ("Role", "Name")
    assert all(plan["approved"] for plan in plans.values())


def test_unknown_identity_requires_one_membership_confirmation_not_a_report_kind(tmp_path):
    path = report_file(tmp_path, title="Unnamed monthly report")
    inspection = inspect_docx(path)
    profile = synthetic_profiles()[0]
    assert analyze_starting_report(inspection, profile, PERIOD).site_relation == "unknown"
    assert analyze_starting_report(inspection, profile, PERIOD, confirmed_sites=profile.facilities).site_relation == "same"


def test_cover_matching_respects_alias_boundaries_and_saved_group_membership(tmp_path):
    north, south = synthetic_profiles()[1].facilities
    path = report_file(tmp_path, title="Demo North")
    assert analyze_starting_report(inspect_docx(path), synthetic_profiles()[0], PERIOD).site_relation == "same"
    path = report_file(tmp_path, title="Western Operations Region")
    group = replace(synthetic_profiles()[1], title="Western Operations Region")
    analysis = analyze_starting_report(inspect_docx(path), synthetic_profiles()[0], PERIOD, (north, south), known_profiles=(group,))
    assert analysis.site_relation == "other" and analysis.source_sites == (north, south)
    unity = Facility("unity", "Unity Hospital", ("Unity",))
    specialty = Facility("specialty", "Unity Specialty Hospital")
    path = report_file(tmp_path, title=specialty.title)
    target = replace(synthetic_profiles()[0], facilities=(unity,))
    assert analyze_starting_report(inspect_docx(path), target, PERIOD, (unity, specialty)).source_sites == (specialty,)


@pytest.mark.parametrize("title", ("Monthly Report", "Report", "Monthly Status Report", "ENFRA Monthly Report", "Demonstration Monthly Report", "Two-Site Monthly Report"))
@pytest.mark.parametrize("scope", (0, 1))
def test_generic_report_design_title_never_identifies_unknown_source_site(tmp_path, title, scope):
    # Actual Word inspection must not turn a generic subtitle into proof that
    # an unknown South site belongs to the saved North site/group design.
    path = report_file(tmp_path, title="Unknown South Hospital", activity=("September 2026 South-only work.",))
    doc = Document(path)
    doc.paragraphs[1].text = title + " · September 2026"
    doc.tables[0].cell(1, 1).text = "Synthetic South Contact"
    doc.save(path)
    target = replace(synthetic_profiles()[scope], title=title)
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, target, PERIOD, known_profiles=(target,))
    assert analysis.site_relation == "unknown" and not analysis.source_sites
    mapped, _ = build_starting_import(path, inspection, automatic_section_plans(inspection, analysis).values())
    assert not any("Synthetic South Contact" in str(block) or "South-only work" in str(block) for block in mapped.blocks)


def test_generic_profile_title_still_allows_actual_facility_evidence(tmp_path):
    path = report_file(tmp_path)
    target = replace(synthetic_profiles()[0], title="Monthly Report")
    assert analyze_starting_report(inspect_docx(path), target, PERIOD).site_relation == "same"


def test_contract_initials_are_not_a_group_identity(tmp_path):
    path = report_file(tmp_path, title="Unknown South Hospital")
    doc = Document(path)
    doc.paragraphs[1].text = "SSC Monthly Report · September 2026"
    doc.save(path)
    target = replace(synthetic_profiles()[1], contract="Synthetic Services Contract", title="SSC Monthly Report")
    assert analyze_starting_report(inspect_docx(path), target, PERIOD).site_relation == "unknown"


def test_dates_need_explicit_year_and_understand_body_date_formats():
    assert mentioned_periods("September inspection") == set()
    assert mentioned_periods("September 3, 2026; 2026-08-31; 9/2/2026") == {(2026, 8), (2026, 9)}


def test_catalog_spelling_does_not_change_same_site_identity(tmp_path):
    profile = synthetic_profiles()[0]
    catalog = Facility("demonstration-north-facility", "Demo North", (profile.facilities[0].title,))
    path = report_file(tmp_path, title="Demo North")
    analysis = analyze_starting_report(inspect_docx(path), profile, PERIOD, (catalog,))
    assert analysis.site_relation == "same" and analysis.source_sites[0].key == "north"


def start_app(monkeypatch, tmp_path, path, *, known_sites=None):
    from app import monthly_report_section_ui as ui
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    upload = BytesIO(path.read_bytes())
    upload.name, upload.size = path.name, len(upload.getvalue())
    real = ui.st.file_uploader
    monkeypatch.setattr(ui.st, "file_uploader", lambda label, *a, **kw: upload if label == "Starting report" else real(label, *a, **kw))
    if known_sites:
        monkeypatch.setattr(ui, "_site_options", lambda contract: known_sites)
    app = AppTest.from_string('''
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_model import synthetic_profiles, ReportPeriod
from app.monthly_report_ui import _field
p = synthetic_profiles()[0]
render_section_setup(p.contract, ReportPeriod(2026, 9), "Synthetic Editor", _field, identity=p)
''', default_timeout=30).run()
    assert not any(button.label == "Analyze report" for button in app.button)
    assert not app.exception
    return app


def save_start(app):
    assert not any(w.label.startswith("This section is ready") for w in app.checkbox)
    next(b for b in app.button if b.label == "Continue to this month’s updates").click().run()
    assert not app.exception and not app.error
    profile = synthetic_profiles()[0]
    return library.load_imported_draft(profile.contract, profile.key)


def test_single_upload_imports_standing_content_and_saves_original(monkeypatch, tmp_path):
    path = report_file(tmp_path, activity=("September 2026 finished work",))
    original = path.read_bytes()
    app = start_app(monkeypatch, tmp_path, path)
    assert not any(w.label == "Sites shown in the starting report" for w in app.multiselect)
    # Monthly work offers no populate choice in the picker.
    assert not any(w.label == "Include this text from the starting report" for w in app.checkbox)
    draft = save_start(app)
    assert all(s.included for s in draft.sections)
    # Standing contacts populate; monthly work starts fresh.
    assert next(b for b in draft.blocks if b.key == "contact_matrix").extra_tables[0].rows
    assert not any("finished work" in b.text for b in draft.blocks)
    assert library.imported_original(draft.profile.contract, draft.profile.key).read_bytes() == original


def test_single_upload_other_site_keeps_target_identity_and_removes_source_contacts(monkeypatch, tmp_path):
    sites = synthetic_profiles()[1].facilities
    path = report_file(tmp_path, title=sites[1].title, activity=("South-only work.",))
    app = start_app(monkeypatch, tmp_path, path, known_sites=sites)
    draft = save_start(app)
    assert draft.profile.facilities == (sites[0],)
    assert not any("Synthetic Contact" in str(b) or "South-only work" in b.text for b in draft.blocks)


def test_unknown_source_site_blocks_start_until_membership_is_confirmed(monkeypatch, tmp_path):
    path = report_file(tmp_path, title="Report without site name", activity=("September 2026 current work",))
    app = start_app(monkeypatch, tmp_path, path)
    assert not any(b.label == "Continue to this month’s updates" for b in app.button)
    selected_site = synthetic_profiles()[0].facilities[0].title
    selector = next(w for w in app.checkbox if w.label == selected_site)
    selector.check().run()
    draft = save_start(app)
    # Membership confirmation unlocks standing content; monthly work still
    # starts fresh and never populates.
    assert next(b for b in draft.blocks if b.key == "contact_matrix").extra_tables[0].rows
    assert not any("current work" in b.text for b in draft.blocks)


def test_older_report_with_no_standing_content_can_start_blank_and_keep_original(monkeypatch, tmp_path):
    path = report_file(tmp_path, month="July 2026", contact=False, activity=("July 2026 completed work",))
    app = start_app(monkeypatch, tmp_path, path)
    draft = save_start(app)
    assert all(s.included for s in draft.sections)
    assert not any(b.text for b in draft.blocks)


def test_new_bytes_under_the_same_filename_are_auto_analyzed_only_once(monkeypatch, tmp_path):
    from app import monthly_report_section_ui as ui
    from app.monthly_report_editor import _signature
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    path = report_file(tmp_path, activity=("September 2026 first version.",))
    original_bytes = path.read_bytes()
    path = report_file(tmp_path, activity=("September 2026 revised version.",))
    revised_bytes = path.read_bytes()
    assert original_bytes != revised_bytes
    current = {"raw": original_bytes}
    real_upload = ui.st.file_uploader

    def uploader(label, *args, **kwargs):
        if label != "Starting report":
            return real_upload(label, *args, **kwargs)
        value = BytesIO(current["raw"])
        value.name = "same-report.docx"
        value.size = len(value.getvalue())
        return value

    original_stage = ui._stage
    called = []

    def stage(upload):
        called.append(upload.getvalue())
        return original_stage(upload)

    monkeypatch.setattr(ui.st, "file_uploader", uploader)
    monkeypatch.setattr(ui, "_stage", stage)
    app = AppTest.from_string('''
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_model import synthetic_profiles, ReportPeriod
from app.monthly_report_ui import _field
p=synthetic_profiles()[0]
render_section_setup(p.contract, ReportPeriod(2026, 9), "Synthetic Editor", _field, identity=p)
''', default_timeout=30).run()
    profile = synthetic_profiles()[0]
    key = "report_setup_" + _signature((profile.contract, profile.key, PERIOD.key)) + "_stage"
    assert len(called) == 1
    first_hash = app.session_state[key][2].sha256
    current["raw"] = revised_bytes
    app.run()
    assert app.session_state[key][2].sha256 != first_hash
    assert len(called) == 2
    app.run()
    assert len(called) == 2
    assert not any(button.label == "Analyze report" for button in app.button)
    assert not app.exception


def test_earlier_report_records_dated_picture_title_with_its_picture(tmp_path):
    # A title typed in the same paragraph as its picture is the picture's
    # caption. The pair stays recorded together against the retained
    # original; monthly pictures start fresh, so neither populates.
    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_heading(profile.facilities[0].title, 0)
    doc.add_paragraph("Monthly Report · July 2026")
    doc.add_heading("2 Monthly Activity Summary", 1)
    data = BytesIO()
    Image.new("RGB", (400, 300), "navy").save(data, "PNG")
    paragraph = doc.add_paragraph()
    paragraph.add_run("Synthetic Vendor — Water Treatment — July 14, 2026")
    paragraph.add_run().add_picture(BytesIO(data.getvalue()), width=Inches(4))
    doc.add_paragraph("July 2026: Repaired the pump.")
    path = tmp_path / "titled-picture.docx"
    doc.save(path)

    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, profile, PERIOD, ())
    title = next(i for i in inspection.items if i.kind == "text" and "Water Treatment" in i.text)
    assert title.id in analysis.older_items
    plans = automatic_section_plans(inspection, analysis)
    # The dated title stays recorded with its picture in the retained
    # original; monthly pictures start fresh, so neither populates.
    activity = plans["activity"]
    not_carried = activity.get("monthly_not_carried", ())
    picture = next(i for i in inspection.items if i.kind == "image")
    assert not_carried.index(title.id) == not_carried.index(picture.id) + 1
    assert activity["destinations"][title.id] == "improvements"
    assert activity["texts"][title.id] == "Synthetic Vendor — Water Treatment — July 14, 2026"
    draft = force_monthly_selection(path, plans, profile)
    assert not any(b.asset_hashes for b in draft.blocks)
    assert "Repaired the pump" not in " ".join(b.text for b in draft.blocks)


def four_picture_file(tmp_path):
    """A North report with four pictures in the Organization section.

    The pictures carry no text labels: bare org pictures fall back to the
    org-chart slot, so all four are held for explicit routing in the
    review instead of being auto-stacked. (The served fixture carries its
    labels in pixels; label pairing is #1190's territory, already tested.)
    """
    north = synthetic_profiles()[0].facilities[0]
    doc = Document()
    doc.add_heading(north.title, 0)
    doc.add_paragraph("Monthly Report · September 2026")
    doc.add_heading("1 Organizational Chart", 1)
    grid = doc.add_table(rows=2, cols=2)
    for row, values in zip(grid.rows, (("Role", "Name"), ("Site lead", "Synthetic Contact"))):
        for cell, value in zip(row.cells, values):
            cell.text = value
    for color in ("navy", "red", "green", "gold"):
        data = BytesIO()
        Image.new("RGB", (400, 300), color).save(data, "PNG")
        doc.add_picture(BytesIO(data.getvalue()), width=Inches(4))
    doc.add_heading("2 Monthly Activity Summary", 1)
    doc.add_paragraph("September 2026 North work completed.")
    path = tmp_path / "synthetic-four-slot.docx"
    doc.save(path)
    return path


def test_subset_source_offers_picture_review_for_covered_site_only(tmp_path):
    north = synthetic_profiles()[1].facilities[0]
    target = synthetic_profiles()[1]
    inspection = inspect_docx(four_picture_file(tmp_path))
    analysis = analyze_starting_report(inspection, target, PERIOD)
    assert analysis.site_relation == "subset"
    assert analysis.source_sites == (north,)
    plans = automatic_section_plans(inspection, analysis)
    organization = plans["organization"]
    assert "4 pictures are set as organization chart; the first is used. You can swap it in the picture choices." in organization["auto_notes"]
    assert organization["approved"] and organization["review_required"]
    assert organization.get("covered_sites") == ("north",)
    pictures = [item for item in inspection.items if item.kind == "image"]
    assert len(pictures) == 4
    # Only the best match defaults to the single-picture org chart page; the
    # rest stay unassigned with the conflict named, never stacked or silently
    # dropped: the review draws its pictures from the section items, and the
    # open question blocks approval until each picture gets a role.
    assert organization["destinations"].get(pictures[0].id) == "org_chart"
    assert not any(item.id in organization["selected"] for item in pictures[1:])
    # The covered site's contact table still flows through the normal review.
    assert any(("Site lead", "Synthetic Contact") in table.rows
               for table in organization["tables"].values())
    # Covered-site narrative flows through too.
    assert any("North work completed" in text for text in plans["activity"]["texts"].values())


def test_subset_import_builds_covered_site_pictures_with_provenance_and_nothing_for_uncovered_site(tmp_path):
    north = synthetic_profiles()[1].facilities[0]
    target = synthetic_profiles()[1]
    path = four_picture_file(tmp_path)
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, target, PERIOD)
    assert analysis.site_relation == "subset"
    assert analysis.source_sites == (north,)
    plans = automatic_section_plans(inspection, analysis)
    organization = plans["organization"]
    pictures = [item for item in inspection.items if item.kind == "image"]
    assert len(pictures) == 4
    # Simulate the reviewer assigning each picture its role in review_pictures.
    slots = ("org_chart", "business_hours_workflow", "after_hours_workflow", "contact_matrix")
    organization["picture_roles"] = {item.id: slot for item, slot in zip(pictures, slots)}
    organization["picture_choices"] = [item.id for item in pictures]
    for item, slot in zip(pictures, slots):
        organization["selected"].append(item.id)
        organization["destinations"][item.id] = slot
    organization["questions"] = ()
    organization["approved"] = True
    mapped, _ = build_starting_import(path, inspection, plans.values(), profile=target, period=PERIOD)
    draft = imported_draft(target, PERIOD, "Synthetic Editor", mapped)
    sha = inspection.sha256
    pictured = [block for block in draft.blocks if block.asset_hashes]
    assert len(pictured) == 4
    assert all(any(value.startswith(f"docx:{sha}:") for value in block.references) for block in pictured)
    assert {block.key for block in pictured} == {"org_chart", "business_hours_workflow", "after_hours_workflow", "contact_matrix"}
    # Nothing at all for the uncovered site: no South text, rows or pictures.
    assert not any("South" in (block.text or "") for block in draft.blocks)
    assert not any("South" in str(row) for block in draft.blocks for table in block.extra_tables for row in table.rows)
    assert not any("South" in caption for block in pictured for caption in block.asset_captions)
    assert next(block for block in draft.blocks if block.key == "contact_matrix").extra_tables[0].rows == (("Site lead", "Synthetic Contact"),)
