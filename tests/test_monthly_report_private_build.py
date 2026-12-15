from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from hashlib import sha256

import pytest

from app import monthly_report_library as library
from app.monthly_report_model import synthetic_profiles
from app.monthly_report_objects import object_path
from app.monthly_report_private_build import current_root, temporary_library
from app.monthly_report_sources import ingest_batch, source_bytes


def files(root):
    return {p.relative_to(root): sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file()}


def test_private_ingest_reuses_normal_parser_without_shared_writes(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[0]
    shared = library._root()
    shared_source = ingest_batch(profile, (('shared.txt', b'shared only'),))[0][0]
    before = files(shared)
    with temporary_library():
        private = current_root()
        assert private != shared and not private.is_relative_to(shared)
        contents, errors = ingest_batch(profile, (('private.csv', b'Item,Value\nPump,3\n'),))
        assert not errors
        source = contents[0].source
        assert contents[0].tables[0].rows == (('Pump', '3'),)
        assert source_bytes(profile, source) == b'Item,Value\nPump,3\n'
        assert source.sha256 == sha256(b'Item,Value\nPump,3\n').hexdigest()
        assert any(str(p).startswith('objects/') for p in files(private))
        with pytest.raises(FileNotFoundError):
            source_bytes(profile, shared_source.source)
        with pytest.raises(ValueError, match='cannot access shared'):
            library._atomic_write(shared / 'manifest.json', b'no')
        assert object_path(shared / (source.sha256 + '.csv')) is None
        assert files(shared) == before
        stale = copy_context()
        with ThreadPoolExecutor() as pool:
            with pytest.raises(ValueError, match='no longer active'):
                pool.submit(stale.run, library._root).result()
    assert not private.exists()
    assert library._root() == shared
    assert files(shared) == before
    with pytest.raises(ValueError, match='no longer active'):
        stale.run(library._root)


def test_private_scratch_is_removed_after_rejection(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    with pytest.raises(RuntimeError, match='operation failed'):
        with temporary_library():
            private = current_root()
            library._atomic_write(private / 'temp.json', b'temporary')
            raise RuntimeError('operation failed')
    assert not private.exists()
    assert not files(tmp_path)


def test_current_reviewed_uploads_generate_real_pair_no_history(tmp_path, monkeypatch):
    from dataclasses import replace
    from io import BytesIO
    from zipfile import ZipFile
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_model import ReportPeriod, synthetic_draft
    from app.monthly_report_private_build import generate_reviewed, inspect_sources

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    period = ReportPeriod(2026, 9)

    def upload(value):
        result = BytesIO(value)
        result.name = 'same-name.txt'
        return result

    exact = b'The example meter was inspected.'
    shared = library._root()
    (shared / 'fixture').mkdir(parents=True)
    (shared / 'fixture' / 'snapshot.json').write_bytes(b'unchanged')
    before = files(shared)
    inspected, errors, receipts = inspect_sources(profile, (upload(exact),))
    assert not errors and receipts[0][1] == 'accepted'
    reviewed = replace(inspected[0].source, classification='Reference only')
    draft = replace(synthetic_draft(profile, period), prepared_by='Synthetic Operator', sources=(reviewed,))
    with pytest.raises(ValueError, match='differ from the reviewed'):
        generate_reviewed(draft, (upload(exact + b' edited'),))
    with pytest.raises(ValueError, match='differ from the reviewed'):
        altered = replace(draft, sources=(replace(reviewed, page_texts=('Changed evidence',)),))
        generate_reviewed(altered, (upload(exact),))
    assert files(shared) == before
    package = generate_reviewed(draft, (upload(exact),), acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf and package.pdf.startswith(b'%PDF-')
    with ZipFile(BytesIO(package.docx)) as docx:
        assert docx.testzip() is None
    after = files(shared)
    assert {p: after[p] for p in before} == before
    assert all(p.parts[0] == 'render-jobs' and digest == sha256(b'').hexdigest()
               for p, digest in after.items() if p not in before)


def test_real_staged_document_keeps_contacts_not_old_work(tmp_path, monkeypatch):
    from dataclasses import replace
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_import import inspect_docx
    from app.monthly_report_model import ReportPeriod
    from app.monthly_report_private_build import starting_draft
    from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans
    from test_monthly_report_start_import import report_file

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'shared'))
    path = report_file(tmp_path, month='August 2026', activity=('August 2026 pump work completed.',))
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    inspection = inspect_docx(path)
    target = ReportPeriod(2026, 9)
    analysis = analyze_starting_report(inspection, profile, target)
    plans = automatic_section_plans(inspection, analysis)
    previous = ReportPeriod(*analysis.source_period)
    draft, _ = starting_draft(path, inspection, profile, target, 'Synthetic Operator', plans.values(),
                              source_period=previous)
    assert draft.period == target
    assert next(b for b in draft.blocks if b.key == 'contact_matrix').extra_tables[0].rows
    assert not any('pump work' in b.text for b in draft.blocks)
    assert not library._root().exists()
    with path.open('ab') as original:
        original.write(b' changed after review')
    with pytest.raises(ValueError, match='changed'):
        starting_draft(path, inspection, profile, target, 'Synthetic Operator', plans.values(),
                       source_period=previous)


def test_private_attached_source_page_keeps_normal_review_gate(tmp_path, monkeypatch):
    from dataclasses import replace
    from io import BytesIO
    import pymupdf
    from app.monthly_report_content_policy import page_fingerprint
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_model import ReportPeriod, default_sections, synthetic_draft
    from app.monthly_report_private_build import generate_reviewed, inspect_sources

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    period = ReportPeriod(2026, 9)
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((45, 120), 'September 15, 2026: Inspected the primary plant pump.')
        raw = pdf.tobytes()

    def upload():
        result = BytesIO(raw)
        result.name = 'service.pdf'
        return result

    inspected, errors, _ = inspect_sources(profile, (upload(),))
    assert not errors
    source = replace(inspected[0].source, classification='Vendor service',
                     facility=profile.facilities[0].title, service_date='2026-09-15', selected_pages=(1,))
    draft = replace(synthetic_draft(profile, period), prepared_by='Synthetic Operator', sources=(source,))
    destinations = ((source.id, 'vendor_reports', 1),)
    with pytest.raises(ValueError, match='Include each selected destination'):
        generate_reviewed(draft, (upload(),), page_destinations=destinations)
    base = next(sec for sec in default_sections() if any(b.key == 'vendor_reports' for b in sec.blocks))
    slot = next(b for b in base.blocks if b.key == 'vendor_reports')
    draft = replace(draft, sections=tuple(replace(sec, included=True, blocks=(*sec.blocks, slot))
                    if sec.key == base.key else sec for sec in draft.sections))
    with pytest.raises(ValueError, match='Check page 1'):
        generate_reviewed(draft, (upload(),), page_destinations=destinations)
    assert not files(tmp_path)
    source = replace(source, client_page_reviews=((1, page_fingerprint(source, 1)),))
    reviewed = replace(draft, sources=(source,))
    package = generate_reviewed(reviewed, (upload(),), page_destinations=destinations)
    with pymupdf.open(stream=package.pdf, filetype='pdf') as actual:
        assert any(len(page.get_image_info()) for page in actual)
        assert any('service.pdf' in page.get_text() for page in actual)
    assert not any('objects' in p.parts or 'library' in p.parts for p in files(tmp_path))
