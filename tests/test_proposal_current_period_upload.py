"""Synthetic next-month proposal intake and retained evidence regression."""
from dataclasses import replace
from datetime import date
from io import BytesIO
from zipfile import ZipFile

from docx import Document
import pymupdf
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_ai as ai, monthly_report_library as library
from app import monthly_report_sources as sources, monthly_report_upload_ui as upload_ui
from app.monthly_report_checks import preflight
from app.monthly_report_contents_pagination import anchor_for
from app.monthly_report_docx import generate_report
from app.monthly_report_import import inspect_docx
from app.monthly_report_model import ReportDraft, ReportPeriod, ResolvedBlock, default_sections, synthetic_draft, synthetic_profiles
from app.monthly_report_preview import section_preview_docx
from app.monthly_report_source_details import correct_source_details
from app.monthly_report_source_manifest import source_manifest
from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans
from app.monthly_report_start_proposals import carry_starting_proposals
from app.monthly_report_structured_uploads import (
    native_update, proposal_page_holds, proposal_row_holds, reader_page_plan, reader_update,
)
from test_monthly_report_start_proposals import _source
from test_proposal_import_decision_evidence import _file, UPLOAD_APP
from tests.conftest import requires_libreoffice


PERIOD = ReportPeriod(2026, 11)
CURRENT = 'Replace synthetic seal and retain bracket'
FUTURE = 'Replace synthetic seal with future revision'
PRICE = '43,210.00'
FUTURE_PRICE = '98,765.00'
HEADERS = ('Facility', 'Proposal ID', 'Quote Date', 'Scope', 'Status', 'Cost')


def _uploaded(profile, name, rows, suffix='.csv'):
    raw = _file(suffix, HEADERS, rows)
    content, attachments = sources.ingest(profile, name + suffix, raw)
    assert not attachments
    return content, raw


@pytest.mark.parametrize('suffix', ['.csv', '.xlsx'])
def test_row_dates_and_sites_are_checked_before_mapping(tmp_path, monkeypatch, suffix):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    profile = synthetic_profiles()[0]
    site = profile.facilities[0].title
    content, original = _uploaded(profile, 'mixed-proposals', (
        (site, 'Q-1', '2026-11-17', CURRENT, 'Pending', '$' + PRICE),
        (site, 'Q-2', '2026-12-01', FUTURE, 'Declined', '$' + FUTURE_PRICE),
        (site, 'Q-3', '01/12/2026', 'Synthetic ambiguous date', 'Pending', '$50'),
        ('Outside Campus', 'Q-4', '2026-11-02', 'Synthetic other campus', 'Pending', '$75'),
        (site, 'Q-5', 'unknown', 'Synthetic unknown date', 'Pending', '$80'),
        (site, 'Q-6', '', 'Synthetic blank date', 'Pending', '$85'),
    ), suffix)
    block = native_update((content,), 'proposals', profile=profile, period=PERIOD)
    assert len(block.rows) == 1
    assert CURRENT in block.rows[0] and 'Pending' in block.rows[0]
    assert [reason for _, _, reason in proposal_row_holds(content, profile, PERIOD)] == [
        'future', 'date', 'site', 'date', 'date']
    assert PRICE not in str(block) and FUTURE_PRICE not in str(block)
    assert sources.source_bytes(profile, content.source) == original


def test_future_target_date_is_not_misread_as_a_future_quote(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    profile = synthetic_profiles()[0]
    raw = _file('.csv', ('Facility', 'Proposal ID', 'Quote Date', 'Target Date', 'Scope', 'Status'),
                ((profile.facilities[0].title, 'Q-6', '2026-11-17', '2027-03-01', CURRENT, 'Pending'),))
    content, _ = sources.ingest(profile, 'synthetic-planned-work.csv', raw)
    assert not proposal_row_holds(content, profile, PERIOD)
    assert len(native_update((content,), 'proposals', profile=profile, period=PERIOD).rows) == 1


def test_later_document_can_corroborate_a_previously_issued_quote(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    profile = synthetic_profiles()[0]
    site = profile.facilities[0].title
    content, _ = _uploaded(profile, 'later-followup', (
        (site, 'Q-9', '2026-10-18', CURRENT, 'Pending', '$50'),))
    later_document = correct_source_details(content.source, profile, date(2026, 12, 1), profile.facilities[0].key)
    content = replace(content, source=later_document)
    assert not proposal_row_holds(content, profile, PERIOD)
    assert len(native_update((content,), 'proposals', profile=profile, period=PERIOD).rows) == 1


def test_reader_and_late_reader_result_cannot_reintroduce_a_held_row(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    profile = synthetic_profiles()[0]
    site = profile.facilities[0].title
    content, _ = _uploaded(profile, 'future-proposal', (
        (site, 'Q-7', '2026-12-03', FUTURE, 'Declined', '$' + FUTURE_PRICE),))
    assert not reader_page_plan((content,), 'proposals', profile=profile, period=PERIOD)[2]
    value = {'items': [{'source': content.source.id, 'page': 1, 'text': '',
                        'row': [site, '', FUTURE, 'Declined'], 'include_page': False}]}
    block, pages = reader_update((content,), 'proposals', value, profile=profile, period=PERIOD)
    assert not block.rows and not pages


@pytest.mark.parametrize('quoted,allowed', [
    ('2026-11-03', True), ('2026-12-03', False), ('01/12/2026', False),
])
def test_reader_uses_the_explicit_date_on_the_quote_page(tmp_path, monkeypatch, quoted, allowed):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    profile = synthetic_profiles()[0]
    site = profile.facilities[0].title
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((72, 72), f'QUOTATION\nFacility: {site}\nQuote Date: {quoted}\n'
                         f'Scope: {CURRENT}\nStatus: Pending\nCompletion Date: 2027-04-01')
        raw = document.tobytes()
    content, _ = sources.ingest(profile, 'synthetic-quote.pdf', raw)
    held = proposal_page_holds(content, PERIOD)
    assert bool(held) != allowed
    plan = reader_page_plan((content,), 'proposals', profile=profile, period=PERIOD)[2]
    assert bool(plan) == allowed
    value = {'items': [{'source': content.source.id, 'page': 1, 'text': '',
                        'row': [site, '', CURRENT, 'Pending'], 'include_page': False}]}
    block, _ = reader_update((content,), 'proposals', value, profile=profile, period=PERIOD)
    assert bool(block.rows) == allowed
    if not allowed:
        # The native table path also cannot detach a row from its quote page.
        table = sources.SourceTable('Synthetic', ('Facility', 'Scope', 'Status'),
                                    ((site, CURRENT, 'Pending'),))
        with_table = replace(content, tables=(table,))
        assert not native_update((with_table,), 'proposals', profile=profile, period=PERIOD).rows
    assert sources.source_bytes(profile, content.source) == raw


def test_quote_date_takes_precedence_over_later_document_date(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    profile = synthetic_profiles()[0]
    site = profile.facilities[0].title
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((72, 72), f'QUOTATION\nFacility: {site}\nDate: 2026-12-03\n'
                         f'Quote Date: 2026-11-03\nScope: {CURRENT}\nStatus: Pending')
        raw = document.tobytes()
    content, _ = sources.ingest(profile, 'synthetic-followup.pdf', raw)
    assert not proposal_page_holds(content, PERIOD)


def test_unqualified_date_on_a_future_quote_is_held_for_review(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    profile = synthetic_profiles()[0]
    site = profile.facilities[0].title
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((72, 72), f'QUOTATION\nFacility: {site}\nDate: 2026-12-03\n'
                         f'Scope: {FUTURE}\nStatus: Pending')
        raw = document.tobytes()
    content, _ = sources.ingest(profile, 'synthetic-quote.pdf', raw)
    assert content.source.classification == 'Proposal / quote'
    assert proposal_page_holds(content, PERIOD) == ((1, 'future'),)
    assert not reader_page_plan((content,), 'proposals', profile=profile, period=PERIOD)[2]


def test_word_quote_hold_explains_that_other_table_rows_need_review(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.setattr(ai, 'ANTHROPIC_API_KEY', '')
    monkeypatch.setattr(ai, 'cached', lambda *args: None)
    profile = synthetic_profiles()[0]
    document = Document()
    document.add_heading('QUOTATION', 1)
    document.add_paragraph('Quote Date: 2026-12-03')
    table = document.add_table(rows=2, cols=3)
    for target, values in zip(table.rows, (('Facility', 'Scope', 'Status'),
                                           (profile.facilities[0].title, FUTURE, 'Pending'))):
        for cell, value in zip(target.cells, values):
            cell.text = value
    stream = BytesIO()
    document.save(stream)
    raw = stream.getvalue()
    stream.seek(0)
    stream.name = 'synthetic-future-quote.docx'
    monkeypatch.setattr(upload_ui.st, 'file_uploader', lambda *args, **kwargs: [stream])
    section = next(section for section in default_sections() if section.key == 'proposals')
    draft = ReportDraft(profile, PERIOD, 'Synthetic Reviewer', (section,),
                        (ResolvedBlock('proposals', 'This month'),))
    app = AppTest.from_string(UPLOAD_APP, default_timeout=20)
    app.session_state['draft'] = draft
    app.run()
    assert not app.exception
    assert not app.session_state['draft'].blocks[0].rows
    assert any('Other table rows in this file also need review' in warning.value for warning in app.warning)
    source, = app.session_state['draft'].sources
    assert sources.source_bytes(profile, source) == raw


def test_manifest_credits_only_the_eligible_source_row_when_output_cells_match(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    profile = synthetic_profiles()[0]
    site = profile.facilities[0].title
    content, _ = _uploaded(profile, 'same-output', (
        (site, 'Q-7', '2026-12-03', CURRENT, 'Pending', '$50'),
        (site, 'Q-8', '2026-11-03', CURRENT, 'Pending', '$60'),))
    corrected = correct_source_details(content.source, profile, date(2026, 11, 3), profile.facilities[0].key)
    content = replace(content, source=corrected)
    block = native_update((content,), 'proposals', profile=profile, period=PERIOD)
    section = next(section for section in default_sections() if section.key == 'proposals')
    draft = ReportDraft(profile, PERIOD, 'Synthetic Reviewer', (section,), (block,), sources=(corrected,))
    items = {item.key: item for item in source_manifest(draft, corrected, content).items}
    assert items['table:1:row:1'].status == 'included'
    assert items['table:1:row:2'].status == 'extracted'


def _body_text(raw):
    document = Document(BytesIO(raw))
    return '\n'.join([*(p.text for p in document.paragraphs),
                       *(cell.text for table in document.tables for row in table.rows for cell in row.cells)])


@requires_libreoffice
def test_october_inventory_and_reviewed_november_proposal_round_trip(
        tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.setattr(ai, 'ANTHROPIC_API_KEY', '')
    monkeypatch.setattr(ai, 'cached', lambda *args: None)
    profile = synthetic_profiles()[0]
    site = profile.facilities[0].title
    inventory = ('Facility', 'Asset ID', 'Equipment', 'Model', 'Replacement year', 'Status')
    prior = _source(tmp_path, profile, month='October 2026', headings=inventory,
                    rows=((site, 'ASSET-41', 'Synthetic pump', 'M-1', '2040', 'Operating'),))
    prior_original = prior.read_bytes()
    inspection = inspect_docx(prior)
    analysis = analyze_starting_report(inspection, profile, PERIOD, confirmed_sites=profile.facilities)
    plans = automatic_section_plans(inspection, analysis)
    started = carry_starting_proposals(synthetic_draft(profile, PERIOD), inspection, analysis,
                                       plans.values(), filename=prior.name)
    assert not started.follow_ups
    assert not any(check.code == 'follow_up' for check in preflight(started))
    proposal, training = (next(s for s in default_sections() if s.key == key)
                          for key in ('proposals', 'training'))
    draft = replace(started, sections=(proposal, training), blocks=(
        ResolvedBlock('proposals', 'This month'),
        ResolvedBlock('training_summary', 'This month', text='Synthetic training note.'),))
    files = []
    originals = []
    for name, when, scope, status, price in (
            ('current', '2026-11-17', CURRENT, 'Pending', PRICE),
            ('future', '2026-12-03', FUTURE, 'Declined', FUTURE_PRICE)):
        raw = _file('.csv', HEADERS, ((site, 'Q-10', when, scope, status, '$' + price),))
        upload = BytesIO(raw)
        upload.name = 'synthetic-' + name + '.csv'
        files.append(upload)
        originals.append(raw)
    monkeypatch.setattr(upload_ui.st, 'file_uploader', lambda *args, **kwargs: files)
    app = AppTest.from_string(UPLOAD_APP, default_timeout=20)
    app.session_state['draft'] = draft
    app.run()
    assert not app.exception
    assert any('1 proposal row(s) remain' in warning.value for warning in app.warning)
    imported = app.session_state['draft']
    block = next(block for block in imported.blocks if block.key == 'proposals')
    assert len(block.rows) == 1 and CURRENT in block.rows[0] and 'Pending' in block.rows[0]
    assert FUTURE not in str(block)

    # A real edit and later reruns/reopen retain the chosen decision once.
    next(button for button in app.button if button.label == 'Edit proposal').click().run()
    next(widget for widget in (*app.text_input, *app.text_area) if widget.label == 'Status').set_value('On hold')
    next(button for button in app.button if button.label == 'Close editing').click().run()
    app.run()
    assert not app.exception
    reviewed = app.session_state['draft']
    block = next(block for block in reviewed.blocks if block.key == 'proposals')
    assert len(block.rows) == 1 and 'On hold' in block.rows[0]
    library.save_snapshot(reviewed, expected_revision=0)
    reopened = library.load_snapshot(profile.contract, profile.key, PERIOD).draft
    assert reopened.blocks == reviewed.blocks
    assert prior.read_bytes() == prior_original
    assert {sources.source_bytes(profile, s) for s in reopened.sources} == set(originals)

    preview = section_preview_docx(reopened, 'proposals')
    package = generate_report(reopened, acknowledged_fingerprint=reopened.fingerprint)
    assert package.pdf, package.pdf_error
    for raw in (preview, package.docx):
        text = _body_text(raw)
        assert text.count(CURRENT) == 1 and 'On hold' in text and FUTURE not in text
        with ZipFile(BytesIO(raw)) as archive:
            for name in archive.namelist():
                if name.endswith(('.xml', '.rels')):
                    data = archive.read(name)
                    assert PRICE.encode() not in data and FUTURE_PRICE.encode() not in data
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        text = ' '.join(' '.join(page.get_text().split()) for page in pdf)
        assert text.count(CURRENT) == 1 and 'On hold' in text and FUTURE not in text
        assert PRICE not in text and FUTURE_PRICE not in text

    next(button for button in app.button if button.label == 'Remove proposal').click().run()
    app.run()
    excluded = app.session_state['draft']
    assert not next(block for block in excluded.blocks if block.key == 'proposals').rows
    empty = generate_report(excluded, acknowledged_fingerprint=excluded.fingerprint)
    assert empty.pdf, empty.pdf_error
    document = Document(BytesIO(empty.docx))
    assert any('Pending & Declined Proposals' in p.text for p in document.paragraphs)
    assert 'None' in [p.text for p in document.paragraphs]
    assert any(link.get('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}anchor') == anchor_for('proposals')
               for p in document.paragraphs for link in p._p.iter('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}hyperlink'))
    with pymupdf.open(stream=empty.pdf, filetype='pdf') as pdf:
        assert any('Pending & Declined Proposals' in item[1] for item in pdf.get_toc())
        assert any('Pending & Declined Proposals' in page.get_text() for page in pdf)
