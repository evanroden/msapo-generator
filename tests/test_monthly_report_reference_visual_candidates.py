"""Synthetic reference artwork stays review-pending when reused by a contract."""

from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json

from docx import Document
from docx.oxml.ns import qn
from PIL import Image
import pytest

from app import monthly_report_library as library
from app import monthly_report_designs as designs
from app import monthly_report_org_chart_defaults as charts
from app import monthly_report_reference_visuals as candidates
from app import monthly_report_workflow_standards as workflows
from app.monthly_report_asset_review import approve_all_assets, pending_asset_indexes
from app.monthly_report_checks import preflight
from app.monthly_report_docx import assemble_docx
from app.monthly_report_guided import _initial_draft
from app.monthly_report_model import Facility, ReportPeriod, ResolvedBlock
from app.monthly_report_setup import new_month_draft
from scripts.qa_reference_report_fixture import CONTRACT, NORTH, SOUTH, build_reference_report
from tests.test_monthly_report_reference_import_t1 import (
    _output_ready_next_month, _save, _start_reference, profile,
)


KEYS = ("cover_photo", "org_chart", "business_hours_workflow", "after_hours_workflow")


def _other_profile():
    return replace(
        profile(), key="cedar-south-monthly-report", title="Cedar South Monthly Report",
        facilities=(Facility("cedar-south", SOUTH),), scope_type="individual", imported_from="",
    )


def _fresh(other_profile, state=None):
    state = state or library.LibraryState(other_profile, 0, (), (), ())
    assets = {}
    draft = _initial_draft(state, ReportPeriod(2026, 10), "Synthetic Operator", assets=assets)
    return draft, assets


def test_reference_pictures_reach_a_fresh_contract_profile_pending_review(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    other_profile = _other_profile()
    fresh, assets = _fresh(other_profile)

    for key in KEYS:
        original = next(block for block in imported.blocks if block.key == key)
        carried = next(block for block in fresh.blocks if block.key == key)
        assert carried.asset_hashes == original.asset_hashes, key
        assert pending_asset_indexes(carried) == tuple(range(len(original.asset_hashes))), key
        assert all(ref.startswith("docx:" + imported.profile.imported_from + ":")
                   for ref in carried.references), key
        assert all(ref in assets for ref in carried.asset_hashes), key

    assert fresh.profile.contract == CONTRACT


def test_subset_reference_preserves_verified_covered_sites(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    document = Document(source)
    next(paragraph for paragraph in document.paragraphs if paragraph.text.startswith("Sites:")).text = "Sites: " + NORTH
    document.save(source)
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    review_path = (library._profile_path(CONTRACT, imported.profile.key) / "imports"
                   / (imported.profile.imported_from + ".json"))
    review = json.loads(review_path.read_text())
    assert review["inferred_source"]["site_relation"] == "subset"
    fresh, _ = _fresh(_other_profile())
    for key in KEYS[1:]:
        assert next(block for block in fresh.blocks if block.key == key).asset_hashes
    organization = next(plan for plan in review["section_plans"] if plan["key"] == "organization")
    organization["covered_sites"] = ["cedar-south"]
    replacement = tmp_path / "changed-subset-review.json"
    replacement.write_text(json.dumps(review))
    replacement.replace(review_path)
    warnings = []
    monkeypatch.setattr("app.monthly_report_guided.st.warning", warnings.append)
    blocked, assets = _fresh(_other_profile())
    assert not assets
    assert all(not next(block for block in blocked.blocks if block.key == key).asset_hashes for key in KEYS)
    assert any("covered sites" in text for text in warnings)


@pytest.mark.parametrize("installed_master", [False, True])
def test_reference_pictures_remain_reviewed_per_report_through_reopen_and_word(monkeypatch, tmp_path, installed_master):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    _save(_start_reference(monkeypatch, tmp_path, source))
    if installed_master:
        from tests.test_monthly_report_designs import master_reference
        master_path = master_reference(tmp_path)
        document = Document(master_path)
        photograph = BytesIO()
        Image.new("RGB", (500, 400), "teal").save(photograph, "PNG")
        photograph.seek(0)
        document.paragraphs[0].add_run().add_picture(photograph)
        document.save(master_path)
        designs.install_master(master_path, actor="Synthetic Operator", expected_revision=0)
    fresh, assets = _fresh(_other_profile())
    fresh = replace(fresh, profile=designs.pin(fresh.profile, latest_master=True))
    checks = preflight(fresh)
    assert {check.block_key for check in checks if check.code == "client_pages"}.issuperset(KEYS)
    with pytest.raises(ValueError, match="picture"):
        assemble_docx(fresh, acknowledged_fingerprint=fresh.fingerprint,
                      asset_loader=lambda ref: assets[ref])

    saved = library.save_snapshot(fresh, expected_revision=0, assets=tuple(assets.items()))
    reopened = library.load_snapshot(CONTRACT, fresh.profile.key, fresh.period)
    assert reopened == saved
    carried = new_month_draft(reopened.draft, ReportPeriod(2026, 11))
    for key in KEYS:
        assert pending_asset_indexes(next(block for block in carried.blocks if block.key == key))

    reviewed = _output_ready_next_month(carried)
    reviewed = library.save_snapshot(reviewed, expected_revision=0).draft
    reviewed = library.load_snapshot(CONTRACT, fresh.profile.key, reviewed.period).draft
    output = assemble_docx(
        reviewed, acknowledged_fingerprint=reviewed.fingerprint,
        asset_loader=lambda ref: library.read_asset(CONTRACT, fresh.profile.key, ref),
    )
    document = Document(BytesIO(output))
    emitted = {sha256(rel.target_part.blob).hexdigest() for rel in document.part.rels.values()
               if rel.reltype.endswith("/image")}
    expected = {reference.rsplit(".", 1)[0]
                for block in reviewed.blocks if block.key in KEYS for reference in block.asset_hashes}
    assert expected <= emitted, (expected, emitted)
    occurrences = Counter(
        sha256(document.part.rels[node.get(qn("r:embed"))].target_part.blob).hexdigest()
        for node in document.element.body.iter(qn("a:blip")) if node.get(qn("r:embed"))
    )
    assert all(occurrences[digest] == 1 for digest in expected)


@pytest.mark.parametrize("choice", ["omitted", "manual", "excluded", "other-contract"])
def test_candidates_never_replace_report_choices_or_cross_contracts(monkeypatch, tmp_path, choice):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    _save(_start_reference(monkeypatch, tmp_path, source))
    other = _other_profile()
    state = None
    if choice in ("omitted", "manual"):
        block = ResolvedBlock("org_chart", "Omit" if choice == "omitted" else "This month",
                              text="" if choice == "omitted" else "Synthetic local note")
        version = library.LibraryVersion("local", "org_chart", "Local", block, "Synthetic Operator", "now")
        state = library.LibraryState(other, 1, (version,), (("org_chart", "local"),), ())
    elif choice == "excluded":
        other = replace(other, excluded_sections=("organization",))
    else:
        other = replace(other, contract="Invented Other Contract")
    fresh, _ = _fresh(other, state)
    chart = next(block for block in fresh.blocks if block.key == "org_chart")
    assert not chart.asset_hashes
    if choice == "omitted":
        assert chart.source == "Omit"
    if choice == "manual":
        assert chart.text == "Synthetic local note"
    if choice == "excluded":
        for key in KEYS[1:]:
            assert not next(block for block in fresh.blocks if block.key == key).asset_hashes
    if choice == "other-contract":
        assert all(not next(block for block in fresh.blocks if block.key == key).asset_hashes for key in KEYS)


def test_no_cover_photograph_is_a_choice_and_an_unused_slot_is_not(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    state = library.LibraryState(_other_profile(), 0, (), (), ())
    fresh, _ = _fresh(_other_profile(), state)
    for references in ((), ("docx:" + imported.profile.imported_from + ":i1",)):
        cover = ResolvedBlock("cover_photo", "Omit", references=references)
        draft = candidates.apply_candidates(
            replace(fresh, blocks=tuple(cover if block.key == "cover_photo" else block for block in fresh.blocks)),
            {}, initial_profile_state=state)
        found = next(block for block in draft.blocks if block.key == "cover_photo")
        assert (found == cover) == bool(references)


def test_only_a_start_without_its_own_report_counts_as_layout_only(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    assert not candidates.layout_only(imported)
    fresh, _ = _fresh(_other_profile())
    assert candidates.layout_only(fresh)
    path = (library._profile_path(CONTRACT, imported.profile.key) / "imports" / (imported.profile.imported_from + ".json"))
    review = json.loads(path.read_text())
    for relation, expected in (("other", True), ("subset", False), ("unknown", False), (None, False)):
        review["inferred_source"]["site_relation"] = relation
        path.write_text(json.dumps(review))
        assert candidates.layout_only(imported) == expected
    path.write_text("damaged")
    assert not candidates.layout_only(imported)


def test_changed_reference_original_does_not_seed_partial_pictures(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    stored = (library._profile_path(CONTRACT, imported.profile.key) / "imports"
              / (imported.profile.imported_from + ".docx"))
    replacement = tmp_path / "changed.docx"
    replacement.write_bytes(b"changed synthetic original")
    replacement.replace(stored)
    warnings = []
    monkeypatch.setattr("app.monthly_report_guided.st.warning", warnings.append)
    fresh, assets = _fresh(_other_profile())
    assert not assets
    assert all(not next(block for block in fresh.blocks if block.key == key).asset_hashes for key in KEYS)
    assert any("original no longer matches" in text for text in warnings)


def test_changed_reference_asset_does_not_seed_partial_pictures(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    chart = next(block for block in imported.blocks if block.key == "org_chart")
    stored = library._profile_path(CONTRACT, imported.profile.key) / "assets" / chart.asset_hashes[0]
    replacement = tmp_path / "changed.png"
    replacement.write_bytes(b"changed synthetic asset")
    replacement.replace(stored)
    warnings = []
    monkeypatch.setattr("app.monthly_report_guided.st.warning", warnings.append)
    fresh, assets = _fresh(_other_profile())
    assert not assets
    assert all(not next(block for block in fresh.blocks if block.key == key).asset_hashes for key in KEYS)
    assert any("integrity check" in text for text in warnings)


@pytest.mark.parametrize("change", ["site-relation", "picture-mapping", "section-omitted",
                                    "picture-deselected", "review-unapproved", "source-pin"])
def test_changed_saved_reference_review_never_seeds_candidates(monkeypatch, tmp_path, change):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    review_path = (library._profile_path(CONTRACT, imported.profile.key) / "imports"
                   / (imported.profile.imported_from + ".json"))
    review = json.loads(review_path.read_text())
    if change == "site-relation":
        review["inferred_source"]["site_relation"] = "other"
    else:
        organization = next(plan for plan in review["section_plans"] if plan["key"] == "organization")
        image_ref = next(block for block in imported.blocks if block.key == "org_chart").asset_provenance[0][1][0]
        item_id = image_ref.rsplit(":", 1)[-1]
        if change == "picture-mapping":
            organization["destinations"][item_id] = "after_hours_workflow"
        elif change == "section-omitted":
            organization["omit"] = True
        elif change == "picture-deselected":
            organization["selected"].remove(item_id)
        elif change == "review-unapproved":
            organization["approved"] = False
        else:
            organization["source_sha256"] = "0" * 64
    replacement = tmp_path / "changed-review.json"
    replacement.write_text(json.dumps(review))
    replacement.replace(review_path)
    warnings = []
    monkeypatch.setattr("app.monthly_report_guided.st.warning", warnings.append)
    fresh, assets = _fresh(_other_profile())
    assert not assets
    assert all(not next(block for block in fresh.blocks if block.key == key).asset_hashes for key in KEYS)
    assert any("review" in text.casefold() for text in warnings)


def test_missing_master_cover_frame_refuses_the_carried_photo(monkeypatch, tmp_path):
    from tests.test_monthly_report_designs import master_reference
    source = build_reference_report(tmp_path / "invented-reference.docx")
    _save(_start_reference(monkeypatch, tmp_path, source))
    designs.install_master(master_reference(tmp_path), actor="Synthetic Operator", expected_revision=0)
    fresh, assets = _fresh(_other_profile())
    fresh = replace(fresh, profile=designs.pin(fresh.profile, latest_master=True))
    reviewed = _output_ready_next_month(fresh)
    with pytest.raises(ValueError, match="native picture frame for cover_photo"):
        assemble_docx(reviewed, acknowledged_fingerprint=reviewed.fingerprint,
                      asset_loader=lambda ref: assets[ref])


def test_published_contract_chart_and_workflow_take_precedence(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    image = BytesIO()
    Image.new("RGB", (12, 12), "purple").save(image, "PNG")
    raw = image.getvalue()
    reference = library.asset_reference(raw, "png")
    for key in ("org_chart", "business_hours_workflow"):
        block = approve_all_assets(ResolvedBlock(key, "This month", asset_hashes=(reference,)))
        changed = replace(imported, blocks=tuple(block if item.key == key else item for item in imported.blocks))
        if key == "org_chart":
            charts.save_default(changed, block, {reference: raw}, scope="contract", expected_revision=0,
                                expected_fingerprint=block.fingerprint, confirmed=True)
        else:
            workflows.save_standard(changed, block, {reference: raw}, expected_revision=0,
                                    expected_fingerprint=block.fingerprint, confirmed=True)
    fresh, _ = _fresh(_other_profile())
    chart = next(block for block in fresh.blocks if block.key == "org_chart")
    workflow = next(block for block in fresh.blocks if block.key == "business_hours_workflow")
    assert chart.asset_hashes == (reference,)
    # This optional workflow remains explicitly omitted until the user chooses
    # the published default; the pending reference must not shadow it.
    assert not workflow.asset_hashes and workflow.source == "Omit"
    used = workflows.use_standard(fresh, workflow, {}, expected_revision=1,
                                  expected_fingerprint=workflow.fingerprint)
    assert used.asset_hashes == (reference,)

    site_image = BytesIO()
    Image.new("RGB", (12, 12), "orange").save(site_image, "PNG")
    site_raw = site_image.getvalue()
    site_ref = library.asset_reference(site_raw, "png")
    site_block = approve_all_assets(ResolvedBlock("org_chart", "This month", asset_hashes=(site_ref,)))
    site_draft = replace(imported, profile=_other_profile(), blocks=tuple(
        site_block if item.key == "org_chart" else item for item in imported.blocks))
    charts.save_default(site_draft, site_block, {site_ref: site_raw}, scope="site", expected_revision=1,
                        expected_fingerprint=site_block.fingerprint, confirmed=True)
    single_site, _ = _fresh(_other_profile())
    combined_profile = replace(profile(), key="cedar-both-monthly-report", imported_from="")
    combined, _ = _fresh(combined_profile)
    # The contract's chart serves every site, also one with an entry of its own.
    assert next(block for block in single_site.blocks if block.key == "org_chart").asset_hashes == (reference,)
    assert next(block for block in combined.blocks if block.key == "org_chart").asset_hashes == (reference,)


def test_concurrent_replays_keep_one_first_fill_version(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    path = candidates._path(CONTRACT) / "manifest.json"
    before = path.read_bytes()
    path.unlink()  # Recreate an empty, isolated contract store for the race.
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(lambda _: candidates.remember_reference(
            imported, source_sha=imported.profile.imported_from), range(8)))
    assert path.read_bytes() == before
    assert candidates._manifest(CONTRACT)["revision"] == 1


def test_failed_report_save_never_records_artwork_candidates(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    app = _start_reference(monkeypatch, tmp_path, source)

    def fail_save(*args, **kwargs):
        raise library.LibraryError("Synthetic save refusal")

    monkeypatch.setattr(library, "save_report_setup", fail_save)
    next(button for button in app.button if button.label == "Continue to this month’s updates").click().run()
    assert any("Synthetic save refusal" in error.value for error in app.error)
    assert not (candidates._path(CONTRACT) / "manifest.json").exists()


def test_candidate_recording_failure_is_visible_after_successful_import(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    app = _start_reference(monkeypatch, tmp_path, source)

    def fail_record(*args, **kwargs):
        raise library.LibraryError("Synthetic candidate refusal")

    monkeypatch.setattr(candidates, "remember_reference", fail_record)
    imported = _save(app)
    assert imported.profile.imported_from
    assert any("contract artwork candidates were not recorded" in warning.value
               and "Synthetic candidate refusal" in warning.value for warning in app.warning)


def _reaccept(imported, source, period, *, change=None):
    """Accept the same Starting Report again for another month, as the UI save does."""
    digest = imported.profile.imported_from
    review_path = (library._profile_path(CONTRACT, imported.profile.key) / "imports"
                   / (digest + ".json"))
    review = json.loads(review_path.read_text())
    review["period"] = period.key
    if change == "picture-mapping":
        organization = next(plan for plan in review["section_plans"] if plan["key"] == "organization")
        image_ref = next(block for block in imported.blocks if block.key == "org_chart").asset_provenance[0][1][0]
        organization["destinations"][image_ref.rsplit(":", 1)[-1]] = "after_hours_workflow"
    draft = new_month_draft(imported, period)
    assets = tuple((reference, library.read_asset(CONTRACT, imported.profile.key, reference))
                   for block in draft.blocks for reference in block.asset_hashes)
    revision = library._read(library._profile_path(CONTRACT, imported.profile.key) / "manifest.json")["revision"]
    library.save_report_setup(
        imported.profile, draft, source, review, assets=assets,
        expected_revision=revision, actor="Synthetic Operator", confirmed=True,
        source_draft=draft)
    contribution, verified = library.starting_contribution(CONTRACT, imported.profile.key, period, digest)
    assert verified
    try:
        candidates.remember_reference(contribution, source_sha=digest)
    except library.LibraryError:
        # The section UI reports a recording refusal as a warning and keeps
        # the import; only a changed review may refuse recording here.
        if change is None:
            raise
    return contribution


def _seeded(fresh):
    return all(next(block for block in fresh.blocks if block.key == key).asset_hashes for key in KEYS)


def test_later_month_reacceptance_keeps_first_fill_candidates(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    fresh, _ = _fresh(_other_profile())
    assert _seeded(fresh)

    _reaccept(imported, source, ReportPeriod(2026, 10))

    fresh, assets = _fresh(_other_profile())
    assert _seeded(fresh)
    for key in KEYS:
        original = next(block for block in imported.blocks if block.key == key)
        carried = next(block for block in fresh.blocks if block.key == key)
        assert carried.asset_hashes == original.asset_hashes, key
        assert pending_asset_indexes(carried) == tuple(range(len(original.asset_hashes))), key
        assert all(ref in assets for ref in carried.asset_hashes), key


def test_later_month_review_changes_do_not_rebind_first_fill_candidates(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    _reaccept(imported, source, ReportPeriod(2026, 10))

    review_path = (library._profile_path(CONTRACT, imported.profile.key) / "imports"
                   / (imported.profile.imported_from + ".json"))
    review = json.loads(review_path.read_text())
    assert review["period"] == "2026-10"
    organization = next(plan for plan in review["section_plans"] if plan["key"] == "organization")
    image_ref = next(block for block in imported.blocks if block.key == "org_chart").asset_provenance[0][1][0]
    organization["destinations"][image_ref.rsplit(":", 1)[-1]] = "after_hours_workflow"
    replacement = tmp_path / "changed-later-review.json"
    replacement.write_text(json.dumps(review))
    replacement.replace(review_path)

    fresh, _ = _fresh(_other_profile())
    assert _seeded(fresh)


def test_same_month_changed_review_still_refuses_candidates(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    _reaccept(imported, source, ReportPeriod(2026, 9), change="picture-mapping")

    warnings = []
    monkeypatch.setattr("app.monthly_report_guided.st.warning", warnings.append)
    fresh, assets = _fresh(_other_profile())
    assert not assets
    assert not _seeded(fresh)
    assert any("review" in text.casefold() for text in warnings)


def _strip_snapshots():
    path = candidates._path(CONTRACT) / "manifest.json"
    state = json.loads(path.read_text())
    for record in state["items"].values():
        record.pop("accepted_review", None)
    path.write_text(json.dumps(state))
    reviews = candidates._path(CONTRACT) / "reviews"
    if reviews.exists():
        for snapshot in reviews.iterdir():
            snapshot.unlink()


def _overwrite_review_period(imported, period_key):
    review_path = (library._profile_path(CONTRACT, imported.profile.key) / "imports"
                   / (imported.profile.imported_from + ".json"))
    review = json.loads(review_path.read_text())
    review["period"] = period_key
    replacement = review_path.with_suffix(".replacement.json")
    replacement.write_text(json.dumps(review))
    replacement.replace(review_path)


def test_legacy_candidates_without_snapshot_fail_closed_after_overwrite(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    _strip_snapshots()
    fresh, _ = _fresh(_other_profile())
    assert _seeded(fresh)

    _overwrite_review_period(imported, "2026-10")
    warnings = []
    monkeypatch.setattr("app.monthly_report_guided.st.warning", warnings.append)
    fresh, assets = _fresh(_other_profile())
    assert not assets
    assert not _seeded(fresh)
    assert any("review" in text.casefold() for text in warnings)


def test_same_month_reacceptance_repairs_legacy_candidates(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    _strip_snapshots()
    _reaccept(imported, source, ReportPeriod(2026, 9))
    state = candidates._manifest(CONTRACT)
    assert all("accepted_review" in record for record in state["items"].values())

    _reaccept(imported, source, ReportPeriod(2026, 10))
    fresh, _ = _fresh(_other_profile())
    assert _seeded(fresh)


def test_tampered_accepted_review_snapshot_never_seeds(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "invented-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    _reaccept(imported, source, ReportPeriod(2026, 10))
    snapshots = list((candidates._path(CONTRACT) / "reviews").glob("*.json"))
    assert snapshots
    for snapshot in snapshots:
        review = json.loads(snapshot.read_text())
        organization = next(plan for plan in review["section_plans"] if plan["key"] == "organization")
        image_ref = next(block for block in imported.blocks if block.key == "org_chart").asset_provenance[0][1][0]
        organization["destinations"][image_ref.rsplit(":", 1)[-1]] = "after_hours_workflow"
        snapshot.write_text(json.dumps(review))

    warnings = []
    monkeypatch.setattr("app.monthly_report_guided.st.warning", warnings.append)
    fresh, assets = _fresh(_other_profile())
    assert not assets
    assert not _seeded(fresh)
    assert any("review" in text.casefold() for text in warnings)
