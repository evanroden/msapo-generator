"""Incident and Capital evidence stay independent in synthetic exports."""
from dataclasses import replace
from io import BytesIO
import pytest
import pymupdf
from docx import Document
from app import monthly_report_sources as sources
from app.monthly_report_capital_replacement import apply, propose
from app.monthly_report_docx import generate_report
from app.monthly_report_model import ReportTable, ResolvedBlock, default_sections
from app.monthly_report_preview import preview_report, section_preview_docx
from app.monthly_report_source_scope import correct_scope
from test_monthly_incident_excerpt_acceptance import packet, accept_from_editor, SAFE, PRIVATE, PRICE
from tests.conftest import requires_libreoffice


@requires_libreoffice
@pytest.mark.parametrize('removed_role', ['incident', 'capital'])
def test_incident_and_capital_verify_independently_and_in_one_actual_export(monkeypatch, tmp_path, removed_role):
    content, _ = packet(monkeypatch, tmp_path)
    draft = accept_from_editor(content)
    site = draft.profile.facilities[0]
    raw = ('Facility,Item,Asset,End of Useful Life,Replacement Date\n'
           f'{site.title},7,PUMP-SYN,2041,2026-08-05\n').encode()
    spreadsheet, _ = sources.ingest(draft.profile, 'synthetic-capital.csv', raw)
    source = correct_scope(replace(spreadsheet.source, classification='Capital renewal'), draft.profile, (site.key,))
    section = next(s for s in default_sections() if s.key == 'capital')
    table = ReportTable(('Facility', 'Item', 'Asset', 'End of Useful Life'),
                        ((site.title, '7', 'PUMP-SYN', '2031'),
                         (site.title, '8', 'OTHER-SYN', '2032')), 'synthetic:capital')
    draft = replace(draft, sections=(*draft.sections, section),
                    blocks=(*draft.blocks, ResolvedBlock('end_of_life', 'Last month', extra_tables=(table,))),
                    sources=(*draft.sources, source))
    candidate, = propose(draft)[0]
    draft = apply(draft, candidate, confirmed=True)
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf, package.pdf_error
    document = Document(BytesIO(package.docx))
    word = '\n'.join(p.text for p in document.paragraphs) + '\n' + '\n'.join(c.text for t in document.tables for r in t.rows for c in r.cells)
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        text = ' '.join(' '.join(page.get_text().split()) for page in pdf)
    for rendered in (word, text):
        assert 'synthetic feed pump' in rendered and '2041' in rendered and '2032 (needs review)' in rendered
        assert PRIVATE not in rendered and PRICE not in rendered
    removed = content.source if removed_role == 'incident' else source
    for path in sources._original_candidates(draft.profile, removed.sha256, removed.suffix):
        path.unlink(missing_ok=True)
    with pytest.raises(ValueError):
        preview_report(draft)
    with pytest.raises(ValueError):
        generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    # Unrelated sections remain previewable with their own evidence intact.
    unaffected = 'capital' if removed_role == 'incident' else 'activity'
    assert section_preview_docx(draft, unaffected)
