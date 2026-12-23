"""Private synthetic saved-version Capital export retains source and scope."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO

from docx import Document
import pymupdf

from app import monthly_report_library as library
from app.monthly_report_capital_replacement import apply, propose
from app.monthly_report_private_export import export_reviewed_snapshot, render_candidate
from test_monthly_capital_replacement import case
from test_monthly_report_private_export import file_snapshot
from tests.conftest import requires_libreoffice


@requires_libreoffice
def test_private_saved_capital_export_preserves_report_state(case, tmp_path, monkeypatch):
    draft, _ = case
    draft = replace(draft, blocks=tuple(replace(block, source='Last month') for block in draft.blocks))
    candidate, = propose(draft)[0]
    reviewed = apply(draft, candidate, confirmed=True)
    saved = library.save_snapshot(reviewed, expected_revision=0, entered_editor='Synthetic reviewer')
    before = file_snapshot(tmp_path)

    def forbid_write(*args, **kwargs):
        raise AssertionError('private export attempted shared write')

    monkeypatch.setattr(library, '_atomic_write', forbid_write)
    monkeypatch.setattr(library, 'save_snapshot', forbid_write)
    monkeypatch.setattr(library, 'save_report_setup', forbid_write)
    projection = render_candidate(saved.draft)
    package = export_reviewed_snapshot(reviewed, saved, owner='isolated-visitor',
                                       acknowledged_fingerprint=projection.fingerprint)
    assert package.pdf, package.pdf_error
    text = ' '.join(cell.text for table in Document(BytesIO(package.docx)).tables
                    for row in table.rows for cell in row.cells)
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        pdf_text = ' '.join(' '.join(page.get_text().split()) for page in pdf)
    for output in (text, pdf_text):
        assert '2041' in output and '2032 (needs review)' in output
    after = file_snapshot(tmp_path)
    allowed = {'monthly_reports/render-jobs/.conversion-lock',
               'monthly_reports/render-jobs/.conversion-mode.lock',
               'monthly_reports/render-jobs/.office-janitor.lock'}
    assert all(path.as_posix() in allowed and digest == sha256(b'').hexdigest()
               for path, digest in after.items() if path not in before)
    assert {path: after[path] for path in before} == before
    assert library.load_snapshot(reviewed.profile.contract, reviewed.profile.key, reviewed.period) == saved
