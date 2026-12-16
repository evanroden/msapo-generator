"""Native site evidence, never a coincidental mention or file-name hint."""
from dataclasses import replace

import pytest

from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_source_details import establish_from_body
from app.monthly_report_sources import ingest


@pytest.mark.parametrize('heading,body,expected', [
    ('Demo North\nIncident review', 'Repairs for this report. See the earlier Demo South update.', 'Demonstration North Facility'),
    ('Demo South\nIncident review', 'For comparison, Demo North completed repairs earlier.', 'Demonstration South Facility'),
    ('Incident review', 'For comparison, Demo North completed repairs earlier.', ''),
    ('Demo North\nDemo South\nIncident review', 'Both sites discussed.', ''),
    ('Demo North\nIncident review', 'Site: Demo South\nBoth sites described.', ''),
    ('Incident review', 'Site: Demo North\nComparison only: Demo South.', 'Demo North'),
])
def test_primary_site_is_native_heading_or_label(tmp_path, monkeypatch, heading, body, expected):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[1]
    raw = f'{heading}\n{body}'.encode()
    for _ in range(2):  # Includes the warm extraction cache path.
        content, _ = ingest(profile, 'Demo-North-2026-09-01.txt', raw)
        assert content.source.facility == expected
        if not expected:
            assert establish_from_body(content.source, profile, ReportPeriod(2026, 9)).facility == ''


def test_contract_heading_protects_single_site_reports(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[1]
    profile = replace(profile, facilities=profile.facilities[:1], scope_type='individual')
    raw = f'{profile.contract} / Other Campus\nIncident review\nComparison only: Demo North.'.encode()
    content, _ = ingest(profile, 'Demo North.txt', raw)
    assert content.source.facility == 'Other Campus'
    assert establish_from_body(content.source, profile, ReportPeriod(2026, 9)).facility == 'Other Campus'


@pytest.mark.parametrize('sites,expected', [(('Demo North','Demo North'),'Demo North'), (('Demo North','Demo South'),''), (('Demo North',''),'')])
def test_named_structured_site_column_requires_all_rows(tmp_path, monkeypatch, sites, expected):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[1]
    raw = ('ID,Site,Task\n' + ''.join(f'{i},{site},Synthetic work\n' for i, site in enumerate(sites))).encode()
    for _ in range(2):
        content, _ = ingest(profile, 'site-rows.csv', raw)
        assert content.source.facility == expected


def test_preflight_blocks_an_old_stored_wrong_site(tmp_path, monkeypatch):
    from app.monthly_report_checks import preflight
    from app.monthly_report_model import ReportDraft, ResolvedBlock, SectionSpec, BlockSpec
    from app.monthly_report_sources import source_reference
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[1]
    profile = replace(profile, facilities=profile.facilities[:1], scope_type='individual')
    raw = f'{profile.contract} / Other Campus\nIncident review\nComparison: Demo North.'.encode()
    source = ingest(profile, 'old-source.txt', raw)[0].source
    source = replace(source, facility=profile.facilities[0].title)
    block = ResolvedBlock('activity_summary', 'This month', text='Reviewed the repair.',
                          references=(source_reference(source, 1),))
    section = SectionSpec('activity', '2', 'Activity', (BlockSpec(block.key, 'rich_text'),))
    draft = ReportDraft(profile, ReportPeriod(2026, 9), 'Synthetic Operator',
                        (section,), (block,), sources=(source,))
    assert any(c.code == 'source_facility' and c.blocking for c in preflight(draft))
