"""#1637 owner decision 2026-12-29: approved org picture roles are saved
for the entire contract, all sites and reports going forward."""
from dataclasses import replace
from io import BytesIO

import pytest
from PIL import Image

from app import monthly_report_library as library
from app import monthly_report_org_chart_defaults as charts
from app import monthly_report_workflow_standards as standards
from app.monthly_report_asset_review import approve_all_assets
from app.monthly_report_model import Facility, ReportPeriod, ResolvedBlock, synthetic_profiles
from app.monthly_report_guided import _initial_draft


@pytest.fixture
def scopes(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    base = synthetic_profiles()[0]
    a1 = replace(base, contract='Synthetic A', key='a1', facilities=(Facility('a1', 'A1'),))
    a2 = replace(a1, key='a2', facilities=(Facility('a2', 'A2'),))
    b1 = replace(a1, contract='Synthetic B', key='b1')
    for p in (a1, a2, b1):
        library.save_profile(p, expected_revision=0, actor='Synthetic Tester', confirmed=True)
    return a1, a2, b1


def fresh(p, month=10):
    return replace(_initial_draft(library.load_profile(p.contract, p.key),
                                  ReportPeriod(2026, month), 'Synthetic Tester'),
                   synthetic=False)


def block_of(d, key):
    return next(b for b in d.blocks if b.key == key)


def with_block(d, b):
    return replace(d, blocks=tuple(b if v.key == b.key else v for v in d.blocks))


def picture(key, color):
    out = BytesIO()
    Image.new('RGB', (12, 12), color).save(out, 'PNG')
    raw = out.getvalue()
    ref = library.asset_reference(raw, 'png')
    return approve_all_assets(ResolvedBlock(key, 'This month', asset_hashes=(ref,))), {ref: raw}


def test_workflow_contract_default_fills_fresh_other_site_report(scopes):
    a1, a2, b1 = scopes
    block, assets = picture('business_hours_workflow', 'navy')
    draft = with_block(fresh(a1), block)
    standards.save_standard(draft, block, assets, expected_revision=0,
                            expected_fingerprint=block.fingerprint, confirmed=True)
    # Fresh report at another site starts with the slot omitted by default;
    # the approved contract diagram must still appear without reupload.
    target = fresh(a2, month=11)
    assert block_of(target, 'business_hours_workflow').source == 'Omit'
    filled_assets = {}
    filled = standards.apply_defaults(target, filled_assets, fresh=True)
    assert block_of(filled, 'business_hours_workflow').asset_hashes == block.asset_hashes
    assert set(filled_assets) == set(block.asset_hashes)
    # A saved/explicit omission is never refilled.
    assert standards.apply_defaults(target, {}) == target
    # No cross-contract leak.
    other = fresh(b1, month=11)
    assert standards.apply_defaults(other, {}, fresh=True) == other


def test_workflow_report_save_advances_contract_default_but_old_report_does_not(scopes):
    a1, a2, _ = scopes
    first, first_assets = picture('business_hours_workflow', 'navy')
    draft = with_block(fresh(a1), first)
    standards.save_standard(draft, first, first_assets, expected_revision=0,
                            expected_fingerprint=first.fingerprint, confirmed=True)
    # Approved replacement saved in a later report at another site advances
    # the contract default for future reports.
    second, second_assets = picture('business_hours_workflow', 'green')
    later = with_block(fresh(a2, month=11), second)
    assert standards.publish_reviewed_workflows(later, second_assets) == ('business_hours_workflow',)
    item = standards.load_standards(a1.contract).workflows[0]
    assert item.block.asset_hashes == second.asset_hashes
    # Saving an older report afterwards must not roll the default back.
    third, third_assets = picture('business_hours_workflow', 'red')
    older = with_block(fresh(a1, month=10), third)
    assert standards.publish_reviewed_workflows(older, third_assets) == ()
    item = standards.load_standards(a1.contract).workflows[0]
    assert item.block.asset_hashes == second.asset_hashes


def test_chart_report_save_publishes_contract_wide_and_contract_wins(scopes):
    a1, a2, b1 = scopes
    site_block, site_assets = picture('org_chart', 'blue')
    site_draft = with_block(fresh(a1), site_block)
    charts.save_default(site_draft, site_block, site_assets, scope='site',
                        expected_revision=0, expected_fingerprint=site_block.fingerprint,
                        confirmed=True)
    # Approved chart saved in an ordinary report becomes the contract chart.
    block, assets = picture('org_chart', 'red')
    draft = with_block(fresh(a2), block)
    assert charts.publish_reviewed_picture(draft, assets, key='org_chart') is True
    for profile in (a1, a2):
        filled_assets = {}
        filled = charts.apply_defaults(fresh(profile, month=11), filled_assets)
        assert block_of(filled, 'org_chart').asset_hashes == block.asset_hashes
    assert charts.apply_defaults(fresh(b1, month=11), {}) == fresh(b1, month=11)
    # Re-saving the contract copy itself does not churn the default.
    filled = charts.apply_defaults(fresh(a1, month=11), {})
    assert charts.publish_reviewed_picture(filled, assets, key='org_chart') is False


def test_contact_picture_saved_contract_wide_for_other_sites_and_months(scopes):
    a1, a2, b1 = scopes
    block, assets = picture('contact_matrix', 'purple')
    draft = with_block(fresh(a1), block)
    assert charts.publish_reviewed_picture(draft, assets, key='contact_matrix') is True
    filled_assets = {}
    filled = charts.apply_defaults(fresh(a2, month=11), filled_assets, key='contact_matrix')
    assert block_of(filled, 'contact_matrix').asset_hashes == block.asset_hashes
    assert set(filled_assets) == set(block.asset_hashes)
    # Populated report copy stays pinned; no cross-contract leak.
    own, _ = picture('contact_matrix', 'orange')
    pinned = with_block(fresh(a2, month=11), own)
    assert charts.apply_defaults(pinned, {}, key='contact_matrix') == pinned
    assert charts.apply_defaults(fresh(b1, month=11), {}, key='contact_matrix') == fresh(b1, month=11)
