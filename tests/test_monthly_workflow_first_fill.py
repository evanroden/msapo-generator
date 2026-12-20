"""Old reviewed diagrams cannot replace a newer contract decision implicitly."""
from dataclasses import replace

from app.monthly_report_asset_review import approve_all_assets
from app.monthly_report_model import ReportPeriod, default_sections
from app import monthly_report_workflow_standards as standards
from test_monthly_report_contract_workflows import isolated, report, image_block, file_bytes


def _reference(color, key="business_hours_workflow"):
    block, assets = image_block(key, color)
    digest = "a" * 64
    source = f"docx:{digest}:item-0001"
    block = approve_all_assets(replace(block, references=(source,),
        asset_provenance=tuple((ref, (source,)) for ref in block.asset_hashes)))
    draft = replace(report(blocks=(block,)), period=ReportPeriod(2026, 8),
                    sections=default_sections())
    return draft, block, assets, digest


def test_old_reference_and_old_report_save_cannot_replace_a_newer_default():
    newer, new_block, new_assets, _ = _reference("green")
    newer = replace(newer, period=ReportPeriod(2026, 11))
    current = standards.save_standard(newer, new_block, new_assets,
        expected_revision=0, expected_fingerprint=new_block.fingerprint, confirmed=True)
    before = file_bytes()
    old, old_block, old_assets, digest = _reference("red")

    assert standards.persist_reference_workflows(old, old_assets, source_sha=digest) == ()
    assert standards.publish_reviewed_workflows(old, old_assets) == ()
    assert standards.load_standards(old.profile.contract) == current
    assert file_bytes() == before

    # Replacing the default is still possible through the explicit control.
    updated = standards.save_standard(old, old_block, old_assets,
        expected_revision=current.revision, expected_fingerprint=old_block.fingerprint, confirmed=True)
    assert updated.revision == current.revision + 1
    assert updated.workflows[0].block.asset_hashes == old_block.asset_hashes


def test_implicit_retention_fills_only_the_missing_contract_slot():
    business, block, assets, _ = _reference("green")
    standards.save_standard(business, block, assets, expected_revision=0,
                            expected_fingerprint=block.fingerprint, confirmed=True)
    old_business, older, older_assets, digest = _reference("red")
    _, after, after_assets, _ = _reference("blue", "after_hours_workflow")
    old = replace(old_business, blocks=(older, after))
    combined = {**older_assets, **after_assets}

    assert standards.persist_reference_workflows(old, combined, source_sha=digest) == ("after_hours_workflow",)
    state = standards.load_standards(old.profile.contract)
    by_key = {item.key: item.block.asset_hashes for item in state.workflows}
    assert by_key == {"business_hours_workflow": block.asset_hashes,
                      "after_hours_workflow": after.asset_hashes}
    assert standards.load_standards("Other contract").revision == 0
