"""F03: preserve an unfinished current report, never promote pending work.

Real invented Starting DOCX, shared save/reopen and current-period native Word/PDF.
Later-rollover checks cover model/storage only, not later-month exports. Not hosted
or authentic customer acceptance. Activity wording is not replaced pre-export.
Populated source boundaries avoid the separately tracked empty-heading defect.
"""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path

from docx import Document
import pymupdf

from app import monthly_report_library as library
from app.monthly_report_docx import generate_report
from app.monthly_report_model import ReportPeriod, OrgChartNode, ResolvedBlock
from app.monthly_report_setup import new_month_draft
from tests.conftest import requires_libreoffice
from tests.test_monthly_auth01_auth02_auth03_output_roundtrip import (
    _activity, _native_words,
)
from tests.test_monthly_report_start_import import report_file, save_start, start_app


COMPLETED = 'September 2026 synthetic pump inspection completed.'
PENDING = 'September 2026 synthetic bearing replacement remains pending; no repair completed.'


@requires_libreoffice
def test_unfinished_current_native_output_and_later_rollover_storage(
        monkeypatch, tmp_path):
    path = report_file(tmp_path, activity=(COMPLETED, PENDING), contact=True)
    document = Document(path)
    for title in ('8 Equipment Performance Issues', '11 Training Summary'):
        document.add_heading(title, level=1)
        document.add_paragraph('Synthetic unreviewed section placeholder.')
    for paragraph in document.paragraphs:
        if paragraph.style.name == 'Heading 1':
            paragraph.paragraph_format.page_break_before = True
    document.save(path)
    original = path.read_bytes()
    imported = save_start(start_app(monkeypatch, tmp_path, path))
    assert imported.period == ReportPeriod(2026, 9)
    # Monthly work starts fresh: neither the activity wording nor the
    # unreviewed placeholders populate. The operator enters the
    # completed/pending wording below.
    assert _activity(imported) is None
    assert sum(b.text.count(COMPLETED) for b in imported.blocks) == 0
    assert sum(b.text.count(PENDING) for b in imported.blocks) == 0
    contacts = next(b for b in imported.blocks if b.key == 'contact_matrix')
    assert contacts.extra_tables[0].rows == (('Site lead', 'Synthetic Contact'),)
    placeholder = 'Synthetic unreviewed section placeholder.'
    assert not any(placeholder in b.text for b in imported.blocks)
    values = {
        'activity_summary': COMPLETED + '\n\n' + PENDING,
        'org_chart': 'Synthetic QA reviewed organization context for this invented facility.',
        'equipment_issues': 'Synthetic QA reviewed equipment issue context for this invented facility.',
        'training_summary': 'Synthetic QA reviewed training evidence for this invented facility.',
    }
    blocks = list(imported.blocks)
    for key, value in values.items():
        index = next((i for i, b in enumerate(blocks) if b.key == key), None)
        block = blocks[index] if index is not None else ResolvedBlock(key, 'This month')
        block = replace(block, text=value)
        if key == 'org_chart':
            # Required preflight setup, not an organization-output assertion.
            block = replace(block, org_nodes=(OrgChartNode('lead', 'Synthetic Lead', 'Lead'),))
        if index is None:
            blocks.append(block)
        else:
            blocks[index] = block
    ready = replace(imported, blocks=tuple(blocks), sections=tuple(
        replace(s, included=True) if s.key in ("activity", "issues", "training", "organization") else s
        for s in imported.sections))
    original_activity = _activity(ready)
    from app.monthly_report_checks import preflight
    assert not [c for c in preflight(ready) if c.blocking]
    assert _activity(ready) == original_activity
    assert all(placeholder not in b.text for b in ready.blocks)
    assert not ready.follow_ups
    saved = library.save_snapshot(ready, expected_revision=0,
                                  entered_editor='Synthetic unfinished-report reviewer')
    reopened = library.load_snapshot(ready.profile.contract, ready.profile.key, ready.period)
    assert reopened == saved
    assert _activity(reopened.draft) == original_activity
    assert next(b for b in reopened.draft.blocks if b.key == 'contact_matrix') == contacts
    package = generate_report(reopened.draft, acknowledged_fingerprint=reopened.draft.fingerprint)
    assert package.docx and package.pdf, package.pdf_error
    output = Path(os.environ.get('INDEPENDENT_OUTPUT', str(tmp_path / 'evidence'))) / 'unfinished-current'
    output.mkdir(parents=True, exist_ok=True)
    for extension, content in (('docx', package.docx), ('pdf', package.pdf)):
        (output / ('SYNTHETIC-Unfinished-2026-09.' + extension)).write_bytes(content)
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        pdf_text = ' '.join(' '.join(p.get_text() for p in pdf).split())
        pages = len(pdf)
    for text in (_native_words(package.docx), pdf_text):
        assert text.count(COMPLETED) == 1
        assert text.count(PENDING) == 1
        assert placeholder not in text
        assert 'bearing replacement completed' not in text
        assert 'bearing replacement remains pending' in text
    # Each edited section must own its words, not merely occur somewhere in
    # the document. Empty native boundaries are separately inventoried.
    word = Document(BytesIO(package.docx))
    paragraphs = [p.text for p in word.paragraphs]
    activity_start = paragraphs.index('2 Monthly Activity Summary')
    issue_start = paragraphs.index('8 Equipment Performance Issues')
    assert [p for p in paragraphs[activity_start + 1:issue_start] if p] == [COMPLETED, PENDING]
    for heading, expected in (('8 Equipment Performance Issues', values['equipment_issues']),
                              ('11 Training Summary', values['training_summary'])):
        index = paragraphs.index(heading)
        assert paragraphs[index + 1] == expected
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        activity_pages = [" ".join(p.get_text().split()) for p in pdf if '2 Monthly Activity Summary' in p.get_text()]
        assert len(activity_pages) == 1
        assert activity_pages[0].count(COMPLETED) == 1
        assert activity_pages[0].count(PENDING) == 1
        assert values['equipment_issues'] not in activity_pages[0]
        assert values['training_summary'] not in activity_pages[0]
        for heading, expected in (('8 Equipment Performance Issues', values['equipment_issues']),
                                  ('11 Training Summary', values['training_summary'])):
            matching = [p.get_text() for p in pdf if heading in p.get_text()]
            assert len(matching) == 1 and expected in matching[0]
    for month in (10, 11):
        following = new_month_draft(reopened.draft, ReportPeriod(2026, month))
        activity = _activity(following)
        assert activity is None or not activity.text
        reopened = library.save_snapshot(following, expected_revision=0,
                                          entered_editor='Synthetic rollover reviewer')
        assert library.load_snapshot(following.profile.contract, following.profile.key,
                                     following.period) == reopened
    prior = library.load_snapshot_version(ready.profile.contract, ready.profile.key,
                                         ready.period, 1)
    assert _activity(prior.draft) == original_activity
    assert library.imported_original(ready.profile.contract, ready.profile.key).read_bytes() == original
    assert path.read_bytes() == original
    (output / 'manifest.json').write_text(json.dumps({
        'synthetic_only': True, 'pages': pages,
        'source_unchanged': True, 'activity_unchanged_before_export': True,
        'files': {extension: sha256(content).hexdigest()
                  for extension, content in (('docx', package.docx), ('pdf', package.pdf))},
    }, indent=2) + '\n')
