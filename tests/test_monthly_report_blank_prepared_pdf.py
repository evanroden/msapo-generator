from dataclasses import replace

import pymupdf
import pytest

from app import monthly_report_library as library
from app.monthly_report_model import synthetic_profiles
from app.monthly_report_sources import ingest_batch


def test_invisible_text_is_not_a_printable_pdf_page(tmp_path, monkeypatch):
    from app.monthly_report_content_policy import page_fingerprint
    from app.monthly_report_sources import prepare_pages

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[0]
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 60), 'Inspected the primary plant pump.', render_mode=3)
        raw = pdf.tobytes()
    parsed, errors = ingest_batch(profile, (('hidden.pdf', raw),))
    assert not errors and 'Inspected' in parsed[0].source.page_texts[0]
    source = replace(parsed[0].source, selected_pages=(1,))
    source = replace(source, client_page_reviews=((1, page_fingerprint(source, 1)),))
    content = replace(parsed[0], source=source)
    with pytest.raises(ValueError, match='visually blank'):
        prepare_pages(profile, (content,), ((source.id, 'improvements', 1),))
    assert not (library._profile_path(profile.contract, profile.key) / 'assets').exists()
