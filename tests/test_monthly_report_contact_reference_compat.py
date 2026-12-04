"""An optional legacy-contact field must not invalidate saved artwork evidence."""

from dataclasses import asdict, replace
from hashlib import sha256
from io import BytesIO
import json

from PIL import Image
import pytest

from app import monthly_report_library as library
from app import monthly_report_org_chart_defaults as charts
from app import monthly_report_reference_visuals as candidates
from app import monthly_report_workflow_standards as workflows
from app.monthly_report_asset_review import approve_all_assets, pending_asset_indexes
from app.monthly_report_model import LegacyContactRecovery, ReportDraft, ReportPeriod, ResolvedBlock, default_sections
from scripts.qa_reference_report_fixture import CONTRACT, build_reference_report
from tests.test_monthly_report_reference_import_t1 import _save, _start_reference, profile
from tests.test_monthly_report_reference_visual_candidates import KEYS, _fresh, _other_profile


@pytest.mark.parametrize("saved_format", ["main", "contact-preview"])
def test_contact_upgrade_keeps_reference_artwork_candidates(monkeypatch, tmp_path, saved_format):
    source_path = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source_path))
    original, verified = library.starting_contribution(
        CONTRACT, imported.profile.key, imported.period, imported.profile.imported_from)
    assert verified
    if saved_format == "main":
        # Recreate the pre-upgrade immutable contribution itself, including
        # its content-addressed name, rather than only changing the registry.
        profile_path = library._profile_path(CONTRACT, imported.profile.key)
        profile_manifest = library._read(profile_path / "manifest.json")
        entries = profile_manifest["starting_contributions"]
        replay_key = imported.period.key + ":" + imported.profile.imported_from
        contribution = library._read(profile_path / "imports" / (entries[replay_key] + ".contribution.json"))
        for item in contribution["draft"]["blocks"]:
            assert item.pop("contact_recovery") is None
        raw = library._json(contribution)
        reference = sha256(raw).hexdigest()
        library._atomic_write(profile_path / "imports" / (reference + ".contribution.json"), raw)
        entries[replay_key] = reference
        library._atomic_write(profile_path / "manifest.json", library._json(profile_manifest))
    path = candidates._path(CONTRACT) / "manifest.json"
    manifest = library._read(path)
    for key, record in manifest["items"].items():
        block = next(item for item in original.blocks if item.key == key)
        payload = asdict(block)
        assert payload["contact_recovery"] is None
        if saved_format == "main":
            payload.pop("contact_recovery")
        record["block"] = sha256(library._json(payload)).hexdigest()
    library._atomic_write(path, library._json(manifest))

    warnings = []
    monkeypatch.setattr("app.monthly_report_guided.st.warning", warnings.append)
    fresh, assets = _fresh(_other_profile())
    assert not warnings
    for key in KEYS:
        block = next(item for item in fresh.blocks if item.key == key)
        assert block.asset_hashes and all(reference in assets for reference in block.asset_hashes)
        assert pending_asset_indexes(block)


def test_contact_compatibility_does_not_accept_changed_content_or_a_populated_recovery():
    block = ResolvedBlock("org_chart", "Last month", text="Synthetic original")
    old_payload = asdict(block)
    old_payload.pop("contact_recovery")
    old_identity = sha256(library._json(old_payload)).hexdigest()
    assert old_identity in candidates._block_digests(block)
    assert old_identity not in candidates._block_digests(replace(block, text="Changed content"))
    assert old_identity not in candidates._block_digests(
        replace(block, contact_recovery=LegacyContactRecovery(text="Retained synthetic contact")))


def test_contact_compatibility_still_refuses_changed_candidate_evidence(monkeypatch, tmp_path):
    source_path = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source_path))
    original, verified = library.starting_contribution(
        CONTRACT, imported.profile.key, imported.period, imported.profile.imported_from)
    assert verified
    chart = next(item for item in original.blocks if item.key == "org_chart")
    changed = asdict(replace(chart, text=chart.text + " Changed synthetic content."))
    changed.pop("contact_recovery")
    path = candidates._path(CONTRACT) / "manifest.json"
    manifest = library._read(path)
    manifest["items"]["org_chart"]["block"] = sha256(library._json(changed)).hexdigest()
    library._atomic_write(path, library._json(manifest))
    warnings = []
    monkeypatch.setattr("app.monthly_report_guided.st.warning", warnings.append)
    fresh, assets = _fresh(_other_profile())
    assert not assets
    assert all(not next(item for item in fresh.blocks if item.key == key).asset_hashes for key in KEYS)
    assert any("artwork changed" in text for text in warnings)


@pytest.mark.parametrize("saved_format", ["main", "contact-preview"])
def test_contact_upgrade_keeps_unchanged_workflow_publication_idempotent(monkeypatch, tmp_path, saved_format):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    output = BytesIO()
    Image.new("RGB", (12, 12), "navy").save(output, "PNG")
    raw = output.getvalue()
    asset = library.asset_reference(raw, "png")
    block = approve_all_assets(ResolvedBlock("business_hours_workflow", "This month", asset_hashes=(asset,)))
    draft = ReportDraft(profile(), ReportPeriod(2026, 9), "Synthetic Operator", default_sections(), (block,))
    current_pinned = workflows._pinned

    def pinned_before_contact_recovery(value, contract, **_kwargs):
        payload = asdict(value)
        assert payload["contact_recovery"] is None
        if saved_format == "main":
            payload.pop("contact_recovery")
        identity = sha256(library._json((workflows._contract(contract), payload))).hexdigest()
        reference = "contract-workflow-standard:v1:" + identity
        return approve_all_assets(ResolvedBlock(
            value.key, "Library", asset_hashes=value.asset_hashes, references=(reference,),
            asset_provenance=tuple((item, (reference,)) for item in value.asset_hashes)))

    monkeypatch.setattr(workflows, "_pinned", pinned_before_contact_recovery)
    first = workflows.save_standard(draft, block, {asset: raw}, expected_revision=0,
                                    expected_fingerprint=block.fingerprint, confirmed=True)
    monkeypatch.setattr(workflows, "_pinned", current_pinned)
    repeated = workflows.save_standard(draft, block, {asset: raw}, expected_revision=1,
                                       expected_fingerprint=block.fingerprint, confirmed=True)
    assert repeated == first


def test_contact_upgrade_keeps_contract_chart_reference_stable(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    output = BytesIO()
    Image.new("RGB", (12, 12), "teal").save(output, "PNG")
    raw = output.getvalue()
    asset = library.asset_reference(raw, "png")
    block = approve_all_assets(ResolvedBlock("org_chart", "This month", asset_hashes=(asset,)))
    draft = ReportDraft(profile(), ReportPeriod(2026, 9), "Synthetic Operator", default_sections(), (block,))
    checked = charts.refresh_asset_source_context(block, draft.sources)
    original = asdict(checked)
    assert original.pop("contact_recovery") is None
    expected = "contract-org-chart:v1:" + sha256(library._json((charts._contract(CONTRACT), "", original))).hexdigest()
    saved = charts.save_default(draft, block, {asset: raw}, scope="contract", expected_revision=0,
                                expected_fingerprint=block.fingerprint, confirmed=True)
    assert saved.charts[0].block.references == (expected,)


def test_retained_contact_cells_are_not_part_of_visible_assembly_evidence(monkeypatch, tmp_path):
    from app.monthly_report_reproducibility import canonical_input_manifest

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    block = ResolvedBlock("contact_matrix", "This month")
    draft = ReportDraft(profile(), ReportPeriod(2026, 9), "Synthetic Operator", default_sections(), (block,))
    recovered = replace(block, contact_recovery=LegacyContactRecovery(
        text="Private synthetic note", rows=(("Private synthetic contact",),)))
    original = canonical_input_manifest(draft)
    after = canonical_input_manifest(replace(draft, blocks=(recovered,)))
    assert after == original
    assert "Private synthetic" not in json.dumps(after)
