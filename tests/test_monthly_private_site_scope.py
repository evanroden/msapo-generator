"""Private jobs retain current contract-wide site evidence without shared writes."""
from dataclasses import replace
from hashlib import sha256

import pytest

from app import monthly_report_directory as directory, monthly_report_library as library
from app.monthly_report_asset_site_scope import scope_asset_tables_to_report
from app.monthly_report_capacity import contract_facilities
from app.monthly_report_designs import BUILTIN_PREFIX
from app.monthly_report_model import (BlockSpec, Facility, ReportDraft, ReportPeriod, ReportProfile,
                                      ReportTable, ResolvedBlock, SectionSpec)
from app.monthly_report_private_build import (generate_reviewed, read_reviewed_intake,
                                              review_prepared, temporary_library)
from app.monthly_report_private_scope import freeze_scope


def _snapshot(root):
    return {str(path.relative_to(root)): sha256(path.read_bytes()).hexdigest()
            for path in root.rglob('*') if path.is_file()}


def _directory(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    north = directory.DirectorySite('north', 'North Campus')
    south = directory.DirectorySite('south', 'South Campus')
    first = directory.save_directory('Synthetic Contract', (north, south), expected_revision=0,
                                     actor='Synthetic reviewer', confirmed=True)
    profile = ReportProfile(first.contract, 'north-report', 'North report',
                            (Facility('north', 'North Campus'),), template=BUILTIN_PREFIX + 'standard')
    return profile, first, north, south


def _draft(profile):
    section = SectionSpec('capital', '1', 'Capital', (BlockSpec('end_of_life', 'table'),))
    table = ReportTable(('Facility', 'Asset'), (('North Campus', 'North pump'),
                                                 ('South Campus', 'South pump')))
    return ReportDraft(profile, ReportPeriod(2026, 9), 'Synthetic reviewer', (section,),
                       (ResolvedBlock('end_of_life', 'Library', extra_tables=(table,)),), synthetic=True)


def test_private_scope_keeps_contract_sites_and_exact_directory_history(tmp_path, monkeypatch):
    profile, first, north, south = _directory(tmp_path, monkeypatch)
    second = directory.save_directory(profile.contract, (north, replace(south, aliases=('Southern',))),
                                      expected_revision=1, actor='Synthetic reviewer', confirmed=True)
    ref = f'directory:{library._contract_directory(first.contract)}:{first.revision}'
    frozen = freeze_scope(profile, (ref,))
    root, draft = library._root(), _draft(profile)
    expected = scope_asset_tables_to_report(draft)
    before = _snapshot(root)
    with temporary_library(prepare=frozen.stage, frozen_scope=frozen):
        assert directory.load_directory(profile.contract) == second
        assert directory.load_directory(profile.contract, first.revision) == first
        assert {site.key for site in contract_facilities(profile)} == {'north', 'south'}
        assert scope_asset_tables_to_report(draft) == expected
        rows = expected.blocks[0].extra_tables[0].rows
        assert rows == (('North Campus', 'North pump'),)
        with pytest.raises(ValueError, match='another contract'):
            contract_facilities(replace(profile, contract='Foreign contract'))
    frozen.verify_current()
    assert _snapshot(root) == before


def test_private_review_expires_when_contract_site_catalog_changes(tmp_path, monkeypatch):
    profile, _, north, south = _directory(tmp_path, monkeypatch)
    draft = _draft(profile)
    identity, _ = review_prepared(draft, ())
    directory.save_directory(profile.contract, (north, replace(south, aliases=('Southern',))),
                             expected_revision=1, actor='Synthetic reviewer', confirmed=True)
    with pytest.raises(ValueError, match='changed after review'):
        generate_reviewed(draft, (), expected_fingerprint=identity, acknowledged_fingerprint=identity)


def test_external_site_scope_cannot_skip_its_exact_review_identity(tmp_path, monkeypatch):
    profile, _, _, _ = _directory(tmp_path, monkeypatch)
    draft = _draft(profile)
    identity, _ = review_prepared(draft, ())
    assert identity != draft.fingerprint
    with pytest.raises(ValueError, match='changed after review'):
        generate_reviewed(draft, (), acknowledged_fingerprint=draft.fingerprint)


def test_private_intake_expires_when_site_catalog_changes(tmp_path, monkeypatch):
    profile, _, north, south = _directory(tmp_path, monkeypatch)
    intake = read_reviewed_intake(profile, ())
    directory.save_directory(profile.contract, (north, replace(south, aliases=('Southern',))),
                             expected_revision=1, actor='Synthetic reviewer', confirmed=True)
    with pytest.raises(ValueError, match='site evidence changed'):
        review_prepared(_draft(profile), (), intake=intake)


def test_private_result_is_discarded_when_site_catalog_changes_during_render(tmp_path, monkeypatch):
    from app import monthly_report_docx

    profile, _, north, south = _directory(tmp_path, monkeypatch)
    draft = _draft(profile)
    identity, checks = review_prepared(draft, ())
    assert not any(item.blocking for item in checks)

    def simulate_other_session(*args, **kwargs):
        # Another request has its own context, and can update the real
        # directory while this isolated operation is rendering.
        from threading import Thread
        failures = []

        def update():
            try:
                directory.save_directory(profile.contract, (north, replace(south, aliases=('Southern',))),
                                         expected_revision=1, actor='Synthetic reviewer', confirmed=True)
            except Exception as exc:
                failures.append(exc)

        worker = Thread(target=update)
        worker.start()
        worker.join()
        assert not failures
        return object()

    monkeypatch.setattr(monthly_report_docx, 'generate_report', simulate_other_session)
    with pytest.raises(ValueError, match='site evidence changed'):
        generate_reviewed(draft, (), expected_fingerprint=identity, acknowledged_fingerprint=identity)
