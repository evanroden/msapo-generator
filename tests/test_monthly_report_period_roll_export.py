"""Starting Report selection, received text and the actual client exports."""
from datetime import date
from hashlib import sha256
from io import BytesIO

from docx import Document
import pymupdf
from streamlit.testing.v1 import AppTest

from app import monthly_report_guided as guided
from app import monthly_report_library as library
from app import monthly_report_start_ui as start_ui
from app import pdf_converter
from app.monthly_report_import import inspect_docx
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans
from conftest import requires_libreoffice
from tests.test_monthly_report_start_import import report_file


FACT = "The pump was repaired in October 2026."
FALSE_FACT = "The pump was repaired in November 2026."
HEADING = "Report for October 2026."
NEW_HEADING = "Report for November 2026."
STANDING = "Synthetic standing pump register row"
SOURCE_NOTE = "Keep the approved planning scope."


WORKSPACE = """
from app.monthly_report_guided import render_guided_workflow
from app.monthly_report_ui import _field, _move
render_guided_workflow("17171717171717171717171717171717", "UTC", _field, _move)
"""


def capital_report(tmp_path, cover, text, *, activity=()):
    path = report_file(tmp_path, month=cover, activity=activity)
    document = Document(path)
    document.add_heading("9 Priority Capital Renewal List", 1)
    for paragraph in (*text, SOURCE_NOTE):
        document.add_paragraph(paragraph)
    table = document.add_table(rows=2, cols=3)
    facility = synthetic_profiles()[0].facilities[0].title
    for row, values in zip(table.rows, (("Facility", "Priority", "Recommendation"), (facility, "2", STANDING))):
        for cell, value in zip(row.cells, values):
            cell.text = value
    document.save(path)
    return path


def upload_start(app, path, raw):
    uploader = next(w for w in app.file_uploader if w.label == "Starting report")
    uploader.upload(path.name, raw, "application/vnd.openxmlformats-officedocument.wordprocessingml.document").run()


def continue_review(app):
    box = next((w for w in app.checkbox if w.label.startswith("This work belongs in")), None)
    if box:
        box.check().run()
    submit = next(b for b in app.button if b.label == "Continue to this month’s updates")
    assert not submit.disabled, [w.value for w in (*app.error, *app.info)]
    submit.click().run()
    assert not app.exception and not app.error, [e.value for e in app.error]


@requires_libreoffice
def test_october_activity_is_excluded_before_continue_and_reopened_word_pdf_are_current(monkeypatch, tmp_path):
    period = ReportPeriod(2026, 11)
    profile = synthetic_profiles()[0]
    # The same old update in Activity and Capital must stay in the original;
    # only the standing Capital table should reach Continue or the output.
    path = capital_report(tmp_path, "October 2026", (HEADING, FACT), activity=(FACT,))
    raw = path.read_bytes()
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, profile, period)
    plans = automatic_section_plans(inspection, analysis)
    assert analysis.source_period == (2026, 10)
    activity_fact, capital_fact = (i for i in inspection.items if i.text == FACT)
    assert activity_fact.id in analysis.older_items
    assert activity_fact.id not in plans["activity"]["selected"]
    assert capital_fact.id in plans["capital"]["prior_capital_notes"]
    assert capital_fact.id not in plans["capital"]["selected"]
    assert capital_fact.id not in plans["capital"]["texts"]
    capital_table = next(i for i in inspection.items if i.section == "capital" and i.kind == "table")
    assert capital_table.id in plans["capital"]["selected"]

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(pdf_converter, "PDF_BACKEND", "libreoffice")
    monkeypatch.setattr(guided, "operator_today", lambda tz: date(2026, 12, 8))
    monkeypatch.setattr(start_ui, "contract_choices", lambda: [profile.contract])
    monkeypatch.setattr(start_ui, "_site_options", lambda contract: profile.facilities)
    app = AppTest.from_string(WORKSPACE, default_timeout=60).run()
    upload_start(app, path, raw)
    next(b for b in app.button if b.label == profile.contract).click().run()
    next(w for w in app.text_input if w.label == "Your name").set_value("Synthetic Editor").run()
    continue_review(app)
    profile, = library.list_profiles(profile.contract)
    saved = library.load_imported_draft(profile.contract, profile.key)
    incoming, verified = library.starting_contribution(profile.contract, profile.key, period, sha256(raw).hexdigest())
    assert saved.period == period
    assert verified
    assert not any(b.key == "activity_summary" and b.text for b in incoming.blocks)
    for draft in (incoming, saved):
        capital = next(b for b in draft.blocks if b.key == "capital_renewal")
        assert not capital.text
        assert [row[-1] for table in capital.extra_tables for row in table.rows] == [STANDING]
    retained = library.imported_original(profile.contract, profile.key)
    assert retained.read_bytes() == raw
    retained_text = "\n".join(p.text for p in Document(retained).paragraphs)
    assert all(text in retained_text for text in (HEADING, FACT, SOURCE_NOTE))

    # Start a fresh Streamlit session for the same device. The application
    # reads its remembered scope and the actual report committed by Continue.
    reopened = AppTest.from_string(WORKSPACE, default_timeout=120).run()
    assert not reopened.exception
    activity = next(w for w in reopened.text_area if w.label == "Activity summary")
    assert activity.value == ""
    assert next(w for w in reopened.text_input if w.label == "Prepared by").value == "Synthetic Editor"
    activity.set_value("A new filter was inspected this month.").run()
    acknowledge = next((w for w in reopened.checkbox if w.label == "I checked these specific warnings"), None)
    if acknowledge:
        acknowledge.check().run()
    generate = next(b for b in reopened.button if b.label == "Create Word and PDF")
    assert not generate.disabled, [w.value for w in (*reopened.warning, *reopened.error)]
    generate.click().run()
    assert not reopened.exception and not reopened.error, [e.value for e in reopened.error]
    package = next(v for k, v in reopened.session_state.filtered_state.items() if k.endswith("_package"))
    assert package.docx and package.pdf and not package.pdf_error
    word = Document(BytesIO(package.docx))
    word_text = "\n".join(
        "".join(node.text or "" for node in paragraph.xpath(".//w:t"))
        for paragraph in word.element.body.xpath(".//w:p")
    )
    with pymupdf.open(stream=package.pdf, filetype="pdf") as pdf:
        pdf_text = "\n".join(page.get_text() for page in pdf)
    for rendered in (word_text, pdf_text):
        text = " ".join(rendered.split())
        assert "November 2026" in text and "A new filter was inspected this month." in text
        assert text.count(STANDING) == 1
        assert not any(prose in text for prose in (HEADING, NEW_HEADING, FACT, FALSE_FACT, SOURCE_NOTE))
    assert path.read_bytes() == raw == library.imported_original(profile.contract, profile.key).read_bytes()


def test_rechoosing_ambiguous_cover_reprojects_same_source_capital_narrative(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    profile = synthetic_profiles()[0]
    from app.monthly_report_period_roll import read_cover_period
    current_note = "November 2026: the synthetic inspection is current."
    path = capital_report(tmp_path, "October 2026 / November 2026", (HEADING, current_note))
    raw = path.read_bytes()
    # Each review runs in a fresh session with no previous widget values;
    # Continue reads the actual last contribution from the saved source.
    review = """
from app import monthly_report_library as library
from app.monthly_report_model import synthetic_profiles, ReportPeriod
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_ui import _field
p = synthetic_profiles()[0]
state = library.load_profile(p.contract, p.key) if library.list_profiles(p.contract) else None
render_section_setup(p.contract, ReportPeriod(2026, 11), "Synthetic Editor", _field, identity=p, state=state)
"""
    target = ReportPeriod(2026, 11)
    for month in (10, 11, 11, 10):
        app = AppTest.from_string(review, default_timeout=45).run()
        upload_start(app, path, raw)
        selector = next(w for w in app.selectbox if w.label == "Reporting month shown by the uploaded source cover")
        selector.set_value((2026, month)).run()
        continue_review(app)
        saved = library.load_imported_draft(profile.contract, profile.key)
        incoming, verified = library.starting_contribution(profile.contract, profile.key, target, sha256(raw).hexdigest())
        assert verified
        source_draft, remembered_cover = read_cover_period(incoming, sha256(raw).hexdigest())
        if month == target.month:
            assert remembered_cover == target
        for draft in (source_draft, saved):
            capital = next(b for b in draft.blocks if b.key == "capital_renewal")
            assert [row[-1] for table in capital.extra_tables for row in table.rows] == [STANDING]
            if month == target.month:
                assert capital.text.count(current_note) == capital.text.count(SOURCE_NOTE) == 1
            else:
                assert not capital.text
            assert HEADING not in capital.text or (draft is source_draft and month == target.month)
        retained = library.imported_original(profile.contract, profile.key)
        assert retained.read_bytes() == raw
        assert all(text in "\n".join(p.text for p in Document(retained).paragraphs)
                   for text in (HEADING, current_note, SOURCE_NOTE))
