"""Capital warnings remain revision-bound when Training assets are scoped."""
from dataclasses import replace

import pymupdf
import pytest

from app.monthly_report_checks import preflight
from app.monthly_report_docx import generate_report
from app.monthly_report_model import ReportTable, ResolvedBlock
from test_monthly_report_asset_site_scope import SECTION, sites
from test_training_asset_appendix_scope import ASSETS, EVENTS, NORTH_ROW, SOUTH_ROW, TRAINING, report, word_text
from tests.conftest import requires_libreoffice


@requires_libreoffice
def test_scoped_training_does_not_reuse_stale_capital_warning_acknowledgment(sites, tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    draft = report(EVENTS, ASSETS)
    table = ReportTable(('Facility', 'Item', 'Asset', 'End of Useful Life'), (
        ('North Campus', '7', 'N-01', '2031'),
        ('South Campus', '8', 'S-02', '2032'),
    ), 'synthetic:capital')
    capital = ResolvedBlock('end_of_life', 'Last month', extra_tables=(table,))
    draft = replace(draft, sections=(TRAINING, SECTION), blocks=(*draft.blocks, capital))
    assert any(c.code == 'capital_replacement_unverified' and not c.blocking for c in preflight(draft))
    with pytest.raises(ValueError, match='Acknowledge the warnings'):
        generate_report(draft)

    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf, package.pdf_error
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        pdf_text = ' '.join(' '.join(page.get_text().split()) for page in pdf)
    for output in (word_text(package.docx), pdf_text):
        assert 'North synthetic equipment finding' in output and '2031 (needs review)' in output
        assert 'South synthetic equipment finding' not in output and '2032' not in output

    changed_assets = replace(ASSETS, rows=(NORTH_ROW, (*SOUTH_ROW[:-1], 'Changed foreign row')))
    changed_training = replace(draft.blocks[0], extra_tables=(EVENTS, changed_assets))
    changed = replace(draft, blocks=(changed_training, capital))
    assert changed.fingerprint != draft.fingerprint
    with pytest.raises(ValueError, match='Acknowledge the warnings'):
        generate_report(changed, acknowledged_fingerprint=draft.fingerprint)
