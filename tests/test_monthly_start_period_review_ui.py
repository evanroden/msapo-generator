"""Synthetic mixed-period starting text cannot silently become current."""
from io import BytesIO

from docx import Document
import pytest
from streamlit.testing.v1 import AppTest

from app.monthly_report_model import synthetic_profiles
from test_monthly_report_start_import import start_app


def _starting_report(tmp_path, paragraphs):
    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_heading(profile.facilities[0].title, 0)
    doc.add_paragraph('Monthly Report · August 2026')
    doc.add_heading('1 Organizational Chart', 1)
    for paragraph in paragraphs:
        doc.add_paragraph(paragraph)
    path = tmp_path / 'synthetic-starting-report.docx'
    doc.save(path)
    return path


def _organization_plan(app):
    plans = next(v for k, v in app.session_state.filtered_state.items()
                 if k.endswith('_section_plans'))
    return plans['organization']


def test_current_date_does_not_auto_approve_bare_prior_month(monkeypatch, tmp_path):
    path = _starting_report(tmp_path, (
        'august vendor service completed; September 2026 pump inspection completed.',
    ))
    app = start_app(monkeypatch, tmp_path, path)
    assert any(item.label == 'This work belongs in September 2026' for item in app.checkbox)
    assert not _organization_plan(app)['approved']


def test_review_covers_prior_month_in_second_combined_paragraph(monkeypatch, tmp_path):
    path = _starting_report(tmp_path, (
        'Standing escalation contact reference.',
        'august vendor service completed for the pump.',
    ))
    app = start_app(monkeypatch, tmp_path, path)
    plan = _organization_plan(app)
    assert len(plan['combined_text_ids']) == 2
    assert plan['combined_text_ids'][1] in plan['period_review_items']
    assert any(item.label == 'This work belongs in September 2026' for item in app.checkbox)
    assert not plan['approved']


@pytest.mark.parametrize('prior', ('May 15', '15th May', '05/15'))
def test_possible_may_date_in_prior_report_requires_review(monkeypatch, tmp_path, prior):
    from app import monthly_report_section_ui as ui

    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_heading(profile.facilities[0].title, 0)
    doc.add_paragraph('Monthly Report · May 2026')
    doc.add_heading('1 Organizational Chart', 1)
    doc.add_paragraph(prior + ' vendor service completed; June 2026 follow-up completed.')
    path = tmp_path / 'synthetic-may-report.docx'
    doc.save(path)
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'runtime'))
    upload = BytesIO(path.read_bytes())
    upload.name, upload.size = path.name, len(upload.getvalue())
    real = ui.st.file_uploader
    monkeypatch.setattr(ui.st, 'file_uploader',
        lambda label, *a, **kw: upload if label == 'Starting report' else real(label, *a, **kw))
    app = AppTest.from_string('''
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_model import synthetic_profiles, ReportPeriod
from app.monthly_report_ui import _field
p = synthetic_profiles()[0]
render_section_setup(p.contract, ReportPeriod(2026, 6), "Synthetic Editor", _field, identity=p)
''', default_timeout=30).run()
    assert not app.exception
    assert any(item.label == 'This work belongs in June 2026' for item in app.checkbox)
    assert not _organization_plan(app)['approved']
