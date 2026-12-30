"""Water update drafting: deterministic draft from the water PDF, human-reviewed.

Owner decision (Evan, 2026-12-11): the tool drafts the monthly Water update
from the water PDF for human review. The draft is editable/approvable before
output; nothing is auto-published. PDF-only and update-only remain valid.
"""
from dataclasses import replace

import pytest
from conftest import requires_libreoffice

from app.monthly_report_model import (
    Facility, ReportDraft, ReportPeriod, ReportProfile, ReportSource, ResolvedBlock,
)
from app.monthly_report_water_update import (
    apply_water_draft, auto_water_update, propose_water_update,
)

PERIOD = ReportPeriod(2026, 11)


def _draft(sources=(), blocks=()):
    profile = ReportProfile("synthetic-contract", "synthetic-profile", "Synthetic",
                            (Facility("north", "Synthetic North"),))
    return ReportDraft(profile, PERIOD, "Synthetic Preparer", (), blocks, sources=sources)


def _water_source(**changes):
    base = ReportSource(
        "a" * 64, "synthetic-water.pdf", "a" * 64, ".pdf", "Water treatment",
        vendor="Synthetic Water Co", service_month="2026-11", facility="north",
        findings="Glycol within range.",
        out_of_limit="Conductivity above limit in loop 2.",
        follow_ups="Re-test loop 2 next visit.",
        actions="Sampled both loops.",
        recommendations="Increase blowdown frequency.",
        page_texts=("Site: Synthetic North\nGlycol within range.\nConductivity above limit in loop 2.\n"
                    "Re-test loop 2 next visit.\nSampled both loops.\nIncrease blowdown frequency.",),
        selected_pages=(1,))
    return replace(base, **changes)


def _update(draft):
    return next((b for b in draft.blocks if b.key == "water_monthly_update"), None)


def test_proposal_drafts_from_extracted_fields_including_recommendations():
    proposal = propose_water_update(_draft(sources=(_water_source(),)))
    assert proposal is not None
    assert "Synthetic Water Co" in proposal.text
    assert "Glycol within range." in proposal.text
    assert "Out of range: Conductivity above limit in loop 2." in proposal.text
    assert "Follow-up: Re-test loop 2 next visit." in proposal.text
    assert "Sampled both loops." in proposal.text
    assert "Recommendation: Increase blowdown frequency." in proposal.text
    assert any(ref.startswith("a" * 64 + ":1:") for ref in proposal.references)
    # A proposal alone never changes the report.
    draft = _draft(sources=(_water_source(),))
    assert _update(draft) is None


def test_proposal_falls_back_to_labeled_page_text_when_fields_are_empty():
    source = _water_source(
        findings="", out_of_limit="", follow_ups="", actions="", recommendations="",
        page_texts=("Site: Synthetic North\n"
                    "Results: All loops sampled and within limits except loop 2.\n"
                    "Conductivity 1,250 units exceeds the control limit.\n"
                    "Recommendation: Increase blowdown frequency.\n"
                    "Invoice amount $500.00 due.\n"
                    "Call 202-555-0187 with questions.",))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    assert "All loops sampled and within limits except loop 2." in proposal.text
    assert "Conductivity 1,250 units exceeds the control limit." in proposal.text
    assert "Increase blowdown frequency." in proposal.text
    assert "$500.00" not in proposal.text
    assert "202-555-0187" not in proposal.text


def test_no_proposal_without_eligible_evidence():
    stale = _water_source(service_month="2026-10", service_date="")
    foreign = _water_source(id="b" * 64, facility="south",
                            page_texts=("Site: Synthetic South\nGlycol within range.",))
    assert propose_water_update(_draft(sources=(stale, foreign))) is None
    assert propose_water_update(_draft()) is None


def test_apply_replace_and_add_make_the_draft_operator_owned():
    source = _water_source()
    proposal = propose_water_update(_draft(sources=(source,)))
    applied = apply_water_draft(_draft(sources=(source,)), proposal.text, proposal.references)
    block = _update(applied)
    assert block.text == proposal.text and block.source == "This month"
    assert set(proposal.references) <= set(block.references)
    assert not any(r.startswith("water-auto:") for r in block.references)
    # Operator-owned now: later source changes never rewrite it.
    assert _update(auto_water_update(replace(applied, sources=()))) == _update(applied)
    added = apply_water_draft(applied, "Operator addition.", (), mode="add")
    assert _update(added).text == proposal.text + "\n\nOperator addition."


def test_apply_refuses_empty_text_and_ai_owned_blocks():
    with pytest.raises(ValueError):
        apply_water_draft(_draft(), "  ", ())
    ai_block = ResolvedBlock("water_monthly_update", "This month", text="AI wording.",
                             ai_written=True)
    with pytest.raises(ValueError):
        apply_water_draft(_draft(blocks=(ai_block,)), "Draft text.", ())


def test_auto_fill_no_longer_publishes_without_review():
    """Silent creation is gone; drafting is offered, not applied."""
    draft = _draft(sources=(_water_source(),))
    assert auto_water_update(draft) == draft


def test_legacy_untouched_auto_fill_still_refreshes_and_withdraws():
    source = _water_source()
    proposal = propose_water_update(_draft(sources=(source,)))
    from app.monthly_report_water_update import _AUTO_PAGE, _MARKER, _digest
    legacy = ResolvedBlock("water_monthly_update", "This month", text=proposal.text,
                           references=(_MARKER + _digest(proposal.text), *proposal.references,
                           *(_AUTO_PAGE + r for r in proposal.references)))
    draft = _draft(sources=(source,), blocks=(legacy,))
    assert auto_water_update(draft) == draft
    withdrawn = auto_water_update(replace(draft, sources=()))
    assert not _update(withdrawn).text
    edited = replace(draft, blocks=(replace(legacy, text=legacy.text + "\n\nMine."),))
    assert auto_water_update(edited) == edited


def test_real_pdf_ingest_produces_a_reviewable_draft(monkeypatch, tmp_path):
    import pymupdf
    from app import monthly_report_sources as sources
    from app.monthly_report_model import synthetic_profiles

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=612, height=792)
        page.insert_text((42, 55),
                         "Water Treatment Results\n"
                         "Facility: Demonstration North Facility\n"
                         "Date: 2026-09-14\n"
                         "Results: Glycol within range in both loops.\n"
                         "Conductivity above limit in loop 2.\n"
                         "Recommendation: Re-test loop 2 next visit.\n"
                         "Invoice amount $500.00.\n")
        raw = pdf.tobytes()
    content, _ = sources.ingest(profile, "water-september.pdf", raw)
    # Page selection is the upload flow's inclusion step; mirror it here.
    selected = replace(content.source, selected_pages=(1,))
    draft = ReportDraft(profile, ReportPeriod(2026, 9), "Synthetic Preparer", (), (),
                        sources=(selected,))
    proposal = propose_water_update(draft)
    assert proposal is not None
    assert "Glycol within range in both loops." in proposal.text
    assert "Conductivity above limit in loop 2." in proposal.text
    assert "Re-test loop 2 next visit." in proposal.text
    assert "$500.00" not in proposal.text


def test_applied_draft_appears_once_before_pages_in_word():
    from io import BytesIO
    from docx import Document
    from app.monthly_report_docx import assemble_docx
    from app.monthly_report_model import default_sections, synthetic_profiles
    from app.monthly_report_asset_review import asset_fingerprint
    import pymupdf

    water = next(s for s in default_sections() if s.key == "water")
    with pymupdf.open() as document:
        page = document.new_page(width=400, height=500)
        page.insert_text((30, 60), "SYNTHETIC WATER VENDOR PAGE")
        raw = page.get_pixmap().tobytes("png")
    profile = synthetic_profiles()[0]
    source = _water_source(facility=profile.facilities[0].key,
                           page_texts=(f"Site: {profile.facilities[0].title}\nGlycol within range.",),
                           findings="Glycol within range.", out_of_limit="",
                           follow_ups="", actions="", recommendations="")
    draft = ReportDraft(profile, PERIOD, "Synthetic Preparer", (water,), (), sources=(source,))
    proposal = propose_water_update(draft)
    assert proposal is not None
    pages = ResolvedBlock("water_reports", "This month", asset_hashes=("synthetic-water.png",),
                          asset_captions=("Synthetic vendor water page.",))
    pages = replace(pages, client_asset_reviews=(asset_fingerprint(pages, 0),))
    applied = apply_water_draft(replace(draft, blocks=(pages,)), proposal.text, proposal.references)
    word = Document(BytesIO(assemble_docx(
        applied, acknowledged_fingerprint=applied.fingerprint, asset_loader=lambda _: raw)))
    text = "\n".join(p.text for p in word.paragraphs)
    assert text.count("Glycol within range.") == 1
    assert text.index("Glycol within range.") < text.index("Synthetic vendor water page.")


def test_water_replace_retires_only_owned_prose_citations_after_source_removal():
    from app.monthly_report_library import block_from_dict
    from dataclasses import asdict

    source_a = _water_source()
    source_b = _water_source(id="b" * 64, sha256="b" * 64, vendor="Synthetic Water B",
                           findings="New synthetic result.", out_of_limit="", actions="",
                           follow_ups="", recommendations="",
                           page_texts=("Site: Synthetic North\nNew synthetic result.",))
    initial = _draft(sources=(source_a,))
    proposal_a = propose_water_update(initial)
    ref_a, = proposal_a.references
    manual = "manual-retained"
    shared_ref = f"{'c' * 64}:2:{'d' * 64}"
    page_block = ResolvedBlock("water_reports", "This month", references=(shared_ref,),
                               asset_hashes=("synthetic-asset.png",))
    original = ResolvedBlock("water_monthly_update", "This month", references=(manual, shared_ref))
    initial = replace(initial, blocks=(original, page_block))
    applied = apply_water_draft(initial, proposal_a.text, (*proposal_a.references, shared_ref))
    first = block_from_dict(asdict(_update(applied)))
    assert first.water_prose_references == (ref_a,)
    replacement = replace(applied, sources=(source_b,), blocks=(first, page_block))
    proposal_b = propose_water_update(replacement)
    added = apply_water_draft(replacement, proposal_b.text, proposal_b.references, mode="add")
    assert ref_a in _update(added).references
    assert proposal_a.text in _update(added).text
    replaced = apply_water_draft(replacement, proposal_b.text, proposal_b.references, mode="replace")
    assert _update(replaced).references == (manual, shared_ref, *proposal_b.references)
    assert _update(replaced).water_prose_references == proposal_b.references
    assert _update(replaced).text == proposal_b.text
    assert replaced.blocks[1] == page_block
    assert replaced.sources == replacement.sources


def test_water_replace_keeps_an_owned_ref_reused_by_picture_provenance():
    from app.monthly_report_model import AssetInstance

    source = _water_source()
    initial = _draft(sources=(source,))
    proposal = propose_water_update(initial)
    first = apply_water_draft(initial, proposal.text, proposal.references)
    ref, = proposal.references
    picture = AssetInstance("synthetic-picture", "distinct-picture.png", (ref,))
    reused = replace(_update(first), asset_hashes=(picture.asset,), asset_instances=(picture,))
    replaced = apply_water_draft(replace(first, blocks=(reused,)), "Replacement synthetic wording.", ())
    assert _update(replaced).references == (ref,)
    assert _update(replaced).water_prose_references == ()
    assert _update(replaced).asset_instances == (picture,)


def test_water_candidate_and_approval_roundtrip_in_active_work(monkeypatch, tmp_path):
    from app import monthly_report_active_work as work
    from app.monthly_report_water_update import (draft_review_for, invalidate_water_approval,
                                                 review_binding, review_is_current, review_scope)

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    token = "b" * 32
    source = _water_source()
    current = ResolvedBlock("water_monthly_update", "This month", text="Synthetic prior wording.")
    draft = _draft(sources=(source,), blocks=(current,))
    proposal = propose_water_update(draft)
    scope = review_scope(draft, "guided-monthly")
    pending = replace(draft_review_for(proposal, current, scope), text="Synthetic edited candidate.")
    work.save(token, draft, expected_revision=0, base_snapshot_revision=0)
    edited = replace(draft, water_draft_review=pending)
    assert edited.fingerprint == draft.fingerprint
    assert work.save(token, edited, expected_revision=1, base_snapshot_revision=0).revision == 2
    accepted = replace(pending, approved=review_binding(pending))
    approved = replace(edited, water_draft_review=accepted)
    assert work.save(token, approved, expected_revision=2, base_snapshot_revision=0).revision == 3
    reopened = work.load(token, draft.profile.contract, draft.profile.key, draft.period).draft
    assert reopened.water_draft_review == accepted
    assert _update(reopened) == current
    assert accepted.approved == review_binding(accepted)
    assert review_is_current(accepted, proposal, current, scope)
    assert not review_is_current(accepted, proposal, current, review_scope(draft, "other-strategy"))
    assert not review_is_current(accepted, proposal, current, review_scope(replace(
        draft, profile=replace(draft.profile, facilities=(Facility("south", "Synthetic South"),))),
        "guided-monthly"))
    assert not review_is_current(accepted, proposal, current, review_scope(replace(
        draft, period=ReportPeriod(2026, 12)), "guided-monthly"))
    new_source = replace(source, page_texts=(source.page_texts[0] + "\nNew synthetic detail.",))
    refreshed = propose_water_update(replace(draft, sources=(new_source,)))
    assert refreshed.text == proposal.text  # Exact evidence changed, visible wording did not.
    assert not review_is_current(accepted, refreshed, current, scope)
    # This is also run on saves from outside the Water page, where the
    # approval widget is not mounted at all.
    changed_elsewhere = invalidate_water_approval(replace(approved, sources=(new_source,)), "guided-monthly")
    assert changed_elsewhere.water_draft_review.text == accepted.text
    assert not changed_elsewhere.water_draft_review.approved
    restored_elsewhere = invalidate_water_approval(replace(changed_elsewhere, sources=(source,)), "guided-monthly")
    assert not restored_elsewhere.water_draft_review.approved
    assert restored_elsewhere.water_draft_review.epoch == accepted.epoch + 1
    assert accepted.approved != review_binding(replace(accepted, text="Another synthetic edit."))
    assert not review_is_current(accepted, proposal, replace(current, text="New baseline."), scope)


@requires_libreoffice
def test_working_water_candidate_does_not_print_before_explicit_use(monkeypatch, tmp_path):
    from io import BytesIO
    import pymupdf
    from docx import Document
    from app import pdf_converter
    from app.monthly_report_asset_review import asset_fingerprint
    from app.monthly_report_docx import assemble_docx
    from app.monthly_report_model import default_sections, synthetic_profiles
    from app.monthly_report_water_update import draft_review_for, review_binding, review_scope

    section = next(item for item in default_sections() if item.key == "water")
    profile = synthetic_profiles()[0]
    site = profile.facilities[0]
    source = _water_source(facility=site.key, findings="New synthetic water observation.",
                           out_of_limit="", actions="", follow_ups="", recommendations="",
                           page_texts=(f"Site: {site.title}\nNew synthetic water observation.",))
    with pymupdf.open() as document:
        page = document.new_page(width=400, height=500)
        page.insert_text((30, 60), "SYNTHETIC WATER VENDOR PAGE")
        raw = page.get_pixmap().tobytes("png")
    pages = ResolvedBlock("water_reports", "This month", asset_hashes=("synthetic-water.png",),
                          asset_captions=("Synthetic vendor page stays.",))
    pages = replace(pages, client_asset_reviews=(asset_fingerprint(pages, 0),))
    prior = ResolvedBlock("water_monthly_update", "This month", text="Previously committed synthetic update.")
    before = ReportDraft(profile, PERIOD, "Synthetic Preparer", (section,), (prior, pages), sources=(source,))
    proposal = propose_water_update(before)
    staged = draft_review_for(proposal, prior, review_scope(before, "guided-monthly"))
    staged = replace(staged, approved=review_binding(staged))
    working = replace(before, water_draft_review=staged)
    reviewed = apply_water_draft(working, staged.text, proposal.references)
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(pdf_converter, "PDF_BACKEND", "libreoffice")
    for name, report, expected, absent in (
            ("before-use", working, prior.text, "New synthetic water observation."),
            ("after-use", reviewed, "New synthetic water observation.", prior.text)):
        word = assemble_docx(report, acknowledged_fingerprint=report.fingerprint, asset_loader=lambda _: raw)
        document = Document(BytesIO(word))
        text = "\n".join(paragraph.text for paragraph in document.paragraphs)
        assert text.count(expected) == 1 and absent not in text
        assert text.index(expected) < text.index(pages.asset_captions[0])
        assert len(document.inline_shapes) == 1
        path = tmp_path / f"{name}.docx"
        path.write_bytes(word)
        with pymupdf.open(pdf_converter.convert_to_pdf(path)) as pdf:
            text = " ".join(" ".join(page.get_text().split()) for page in pdf)
            assert text.count(expected) == 1 and absent not in text
            assert text.index(expected) < text.index(pages.asset_captions[0])
            assert sum(bool(page.get_images()) for page in pdf) >= 1


def test_water_editor_offers_candidate_and_reopens_review_without_changing_prose():
    from streamlit.testing.v1 import AppTest

    source = _water_source()
    prior = ResolvedBlock("water_monthly_update", "This month", text="Committed synthetic wording.")
    withdrawn = _water_source(id="c" * 64, sha256="c" * 64)
    old_ref, = propose_water_update(_draft(sources=(withdrawn,))).references
    prior = replace(prior, references=(old_ref, "manual-retained"))
    report = _draft(sources=(source,), blocks=(prior,))
    script = """
import streamlit as st
from app.monthly_report_water_draft_ui import render_water_draft
current = st.session_state.report
updated, blocks = render_water_draft(current, {block.key:block for block in current.blocks},
                                     'synthetic_water_qa', lambda key, default: key)
st.session_state.report = updated
"""
    page = AppTest.from_string(script)
    page.session_state.report = report
    page.run()
    assert not page.exception
    assert [widget.label for widget in page.text_area] == ["Review and edit draft"]
    assert "Glycol within range." in page.text_area[0].value
    assert _update(page.session_state.report) == prior
    page.text_area[0].set_value("Reviewed synthetic edit.").run()
    page.checkbox[0].check().run()
    assert not page.exception
    assert _update(page.session_state.report) == prior
    preserved = page.session_state.report

    reopened = AppTest.from_string(script)
    reopened.session_state.report = preserved
    reopened.run()
    assert not reopened.exception
    assert reopened.text_area[0].value == "Reviewed synthetic edit."
    assert reopened.checkbox[0].value
    replace_button = next(widget for widget in reopened.button if widget.label == "Use / replace update")
    assert not replace_button.disabled
    changed = replace(source, page_texts=(source.page_texts[0] + "\nRevised synthetic evidence.",))
    reopened.session_state.report = replace(preserved, sources=(changed,))
    reopened.run()
    assert not reopened.exception
    assert reopened.text_area[0].value == "Reviewed synthetic edit."
    assert next(widget for widget in reopened.button if widget.label == "Use / replace update").disabled
    assert reopened.session_state.report.water_draft_review.approved == ""
    assert _update(reopened.session_state.report) == prior
    # Restoring the old evidence must not turn a retained widget state into a
    # fresh user approval, even though the retained candidate is again exact.
    invalidated = reopened.session_state.report
    reopened.session_state.report = replace(invalidated, sources=(source,))
    reopened.run()
    assert not reopened.exception
    assert not reopened.checkbox[0].value
    assert next(widget for widget in reopened.button if widget.label == "Use / replace update").disabled
    assert reopened.session_state.report.water_draft_review.approved == ""
    reopened.checkbox[0].check().run()
    assert not reopened.exception
    assert not next(widget for widget in reopened.button if widget.label == "Use / replace update").disabled
    assert reopened.session_state.report.water_draft_review.approved != preserved.water_draft_review.approved
    assert _update(reopened.session_state.report) == prior
    confirm = next(widget for widget in reopened.checkbox if widget.label.startswith("Remove old prose citation"))
    assert not confirm.value
    confirm.check().run()
    next(widget for widget in reopened.button if widget.label == "Use / replace update").click().run()
    assert not reopened.exception
    assert old_ref not in _update(reopened.session_state.report).references
    assert "manual-retained" in _update(reopened.session_state.report).references
    assert _update(reopened.session_state.report).text == "Reviewed synthetic edit."


def test_refresh_after_dismissal_restores_current_proposal_and_requires_new_approval():
    from streamlit.testing.v1 import AppTest

    report = _draft(sources=(_water_source(),), blocks=(
        ResolvedBlock("water_monthly_update", "This month", text="Committed wording."),))
    proposal = propose_water_update(report)
    page = AppTest.from_string('''
import streamlit as st
from app.monthly_report_ui import _field, preserve_report_draft_state, restore_report_draft_state
from app.monthly_report_water_draft_ui import render_water_draft
restore_report_draft_state()
current = st.session_state.report
updated, _ = render_water_draft(current, {b.key: b for b in current.blocks}, 'synthetic_water_refresh', _field)
st.session_state.report = updated
preserve_report_draft_state()
''')
    page.session_state.report = report
    page.run()
    page.text_area[0].set_value("Unapplied edited wording.").run()
    page.checkbox[0].check().run()
    assert page.session_state.report.water_draft_review.approved
    next(button for button in page.button if button.label == "Dismiss draft").click().run()
    assert _update(page.session_state.report) == _update(report)
    page.run()
    next(button for button in page.button if button.label == "Show draft from current sources").click().run()
    assert not page.exception
    assert page.text_area[0].value == proposal.text
    assert page.session_state.report.water_draft_review.text == proposal.text
    assert not page.checkbox[0].value
    assert next(button for button in page.button if button.label == "Use / replace update").disabled
    assert _update(page.session_state.report) == _update(report)


def test_shared_latest_and_history_never_carry_private_water_review(monkeypatch, tmp_path):
    from app import monthly_report_active_work as work, monthly_report_library as library
    from app.monthly_report_recovery_save import rebase_water_review, save as browser_save
    from app.monthly_report_water_update import draft_review_for, review_binding, review_scope
    import json

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    report = _draft(sources=(_water_source(),))
    proposed = propose_water_update(report)
    applied = apply_water_draft(report, proposed.text, proposed.references)
    new_source = _water_source(id="b" * 64, sha256="b" * 64, findings="Synthetic revised water reading.")
    report = replace(applied, sources=(*applied.sources, new_source))
    next_proposal = propose_water_update(report)
    candidate = replace(draft_review_for(next_proposal, _update(report), review_scope(report, "guided-monthly")),
                        text="Private synthetic pending wording.")
    approved = replace(candidate, approved=review_binding(candidate))
    private = replace(report, water_draft_review=approved)
    token = "b" * 32
    scope = (report.profile.contract, report.profile.key, PERIOD)
    state = {"synthetic_revision": 0}
    recovery_scope = (*scope[:2], PERIOD.key, "d" * 32)
    initial = browser_save(state, "synthetic", recovery_scope, token, private, {})
    published = library.save_snapshot(private, expected_revision=0)
    assert published.draft.water_draft_review is None
    state["synthetic_revision"] = published.revision
    rebased = rebase_water_review(state, "synthetic", recovery_scope, token, published.draft, approved, {})
    assert rebased.revision > initial.revision
    assert rebased.base_snapshot_revision == published.revision

    for loaded in (library.load_snapshot(*scope), library.load_snapshot_version(*scope, 1)):
        assert loaded.draft.water_draft_review is None
        assert _update(loaded.draft).water_prose_references == proposed.references
    folder = library._profile_path(*scope[:2], snapshots=True)
    for path in (folder / "2026-11.json", folder / "history" / "2026-11-00000001.json"):
        raw = path.read_text()
        assert "water_draft_review" not in json.loads(raw)["draft"]
        assert approved.text not in raw and approved.approved not in raw
    assert work.load("", *scope) is None
    assert work.load("c" * 32, *scope) is None
    assert work.load(token, *scope).draft.water_draft_review == approved


def test_historical_replace_only_retires_withdrawn_citation_explicitly_reviewed_as_prose():
    from app.monthly_report_checks import preflight
    from app.monthly_report_model import BlockSpec, SectionSpec
    from app.monthly_report_water_update import withdrawn_water_refs

    source_a = _water_source()
    source_b = _water_source(id="b" * 64, sha256="b" * 64, vendor="Synthetic replacement vendor")
    ref_a, = propose_water_update(_draft(sources=(source_a,))).references
    manual_ref = "manual-retained"
    page = ResolvedBlock("water_reports", "This month", text="Synthetic retained vendor page.")
    original = ResolvedBlock("water_monthly_update", "This month", text="Prior synthetic wording.",
                             references=(ref_a, manual_ref))
    draft = _draft(sources=(source_b,), blocks=(original, page))
    draft = replace(draft, sections=(SectionSpec("water", "8", "Water", (
        BlockSpec(original.key, "Update"), BlockSpec(page.key, "Vendor reports"))),))
    proposal = propose_water_update(draft)
    assert withdrawn_water_refs(draft, original) == (ref_a,)
    retained = apply_water_draft(draft, proposal.text, proposal.references)
    assert any(check.code == "source_missing" for check in preflight(retained))
    repaired = apply_water_draft(draft, proposal.text, proposal.references, retire_unowned=(ref_a,))
    assert not any(check.code == "source_missing" for check in preflight(repaired))
    assert _update(repaired).references == (manual_ref, *proposal.references)
    assert repaired.blocks[1] == page
    assert repaired.sources == draft.sources
    shared = replace(draft, blocks=(original, replace(page, references=(ref_a,))))
    with pytest.raises(ValueError, match="can no longer be removed safely"):
        apply_water_draft(shared, proposal.text, proposal.references, retire_unowned=(ref_a,))
    with pytest.raises(ValueError, match="can no longer be removed safely"):
        apply_water_draft(draft, proposal.text, proposal.references, mode="add", retire_unowned=(ref_a,))


def test_matching_water_wording_offers_exact_citation_only_correction():
    from streamlit.testing.v1 import AppTest
    from app.monthly_report_checks import preflight
    from app.monthly_report_model import AssetInstance, BlockSpec, SectionSpec
    from app.monthly_report_water_update import matching_water_citation_repairs, retire_matching_water_citation

    withdrawn = _water_source()
    retained = _water_source(id="b" * 64, sha256="b" * 64, vendor="Synthetic replacement vendor")
    old_ref, = propose_water_update(_draft(sources=(withdrawn,))).references
    original = _draft(sources=(retained,))
    proposed = propose_water_update(original)
    current = _update(apply_water_draft(original, proposed.text, proposed.references))
    pic = AssetInstance("synthetic-vendor-page", "vendor-page.png", proposed.references)
    protected_ref = "manual-reference"
    current = replace(current, references=(*current.references, protected_ref, old_ref),
                      asset_hashes=(pic.asset,), asset_instances=(pic,))
    page = ResolvedBlock("water_reports", "This month", text="Synthetic retained vendor page.",
                         references=proposed.references)
    section = SectionSpec("water", "8", "Water", (BlockSpec(current.key, "Update"),
                                                   BlockSpec(page.key, "Vendor pages")))
    report = replace(original, blocks=(current, page), sections=(section,))
    assert propose_water_update(report) is None
    assert any(c.code == "source_missing" for c in preflight(report))
    [(reference, binding)] = matching_water_citation_repairs(report)
    assert reference == old_ref
    with pytest.raises(ValueError, match="no longer eligible"):
        retire_matching_water_citation(replace(report, sources=(retained, withdrawn)), old_ref, binding)
    with pytest.raises(ValueError, match="no longer eligible"):
        retire_matching_water_citation(report, proposed.references[0], binding)

    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_water_draft_ui import render_water_draft
report = st.session_state.report
updated, blocks = render_water_draft(report, {b.key: b for b in report.blocks},
                                    'synthetic_citation_repair', lambda key, default: key)
st.session_state.report = updated
''')
    app.session_state.report = report
    app.run()
    assert not app.exception
    assert not app.text_area
    assert app.session_state.report == report
    assert any(c.code == "source_missing" for c in preflight(app.session_state.report))
    assert [button.label for button in app.button] == [f"Confirm removal of source {withdrawn.id[:8]}, page 1 citation"]
    app.button[0].click().run()
    assert not app.exception
    revised = app.session_state.report
    assert not any(c.code == "source_missing" for c in preflight(revised))
    assert _update(revised) == replace(current, references=(*proposed.references, protected_ref))
    assert revised.blocks[1] == page and revised.sources == report.sources and revised.sections == report.sections
    app.run()
    assert not app.button


def test_matching_water_wording_can_replace_a_withdrawn_owned_citation():
    from streamlit.testing.v1 import AppTest
    from app.monthly_report_checks import preflight
    from app.monthly_report_model import BlockSpec, SectionSpec
    from app.monthly_report_water_update import matching_water_citation_repairs, retire_matching_water_citation

    old_source = _water_source()
    new_source = replace(old_source, id="b" * 64, sha256="b" * 64)
    initial = _draft(sources=(old_source,), blocks=(ResolvedBlock("water_monthly_update", "This month"),))
    old = propose_water_update(initial)
    applied = apply_water_draft(initial, old.text, old.references)
    current = _update(applied)
    page = ResolvedBlock("water_reports", "This month", text="Retained vendor page.")
    report = replace(applied, sources=(new_source,), blocks=(current, page),
                     sections=(SectionSpec("water", "8", "Water", (
                         BlockSpec(current.key, "Update"), BlockSpec(page.key, "Vendor pages"))),))
    matching = propose_water_update(report, include_matching=True)
    assert matching.text == current.text and propose_water_update(report) is None
    [(reference, binding)] = matching_water_citation_repairs(report)
    assert reference == old.references[0]
    repaired = retire_matching_water_citation(report, reference, binding)
    assert _update(repaired).text == current.text
    assert _update(repaired).references == matching.references
    assert _update(repaired).water_prose_references == matching.references
    assert repaired.sources == report.sources and repaired.blocks[1] == page
    assert any(check.code == "source_missing" for check in preflight(report))
    assert not any(check.code == "source_missing" for check in preflight(repaired))
    with pytest.raises(ValueError, match="no longer eligible"):
        retire_matching_water_citation(replace(report, sources=(old_source, new_source)), reference, binding)
    assert matching_water_citation_repairs(replace(
        report, sources=(replace(new_source, facility="foreign-site"),))) == ()
    assert matching_water_citation_repairs(replace(
        report, sources=(replace(new_source, findings="Different synthetic finding."),))) == ()
    shared = replace(report, blocks=(current, replace(page, references=(reference,))))
    assert matching_water_citation_repairs(shared) == ()
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_water_draft_ui import render_water_draft
report = st.session_state.report
updated, _ = render_water_draft(report, {b.key: b for b in report.blocks},
                                'synthetic_owned_citation', lambda key, default: key)
st.session_state.report = updated
''')
    app.session_state.report = report
    app.run()
    assert not app.exception and app.session_state.report == report
    assert [button.label for button in app.button] == [
        f"Confirm replacement of source {old_source.id[:8]}, page 1 citation"]
    app.button[0].click().run()
    assert not app.exception and app.session_state.report == repaired


def _water_editor_app(report, prefix):
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_string(f'''
import streamlit as st
from app.monthly_report_water_draft_ui import render_water_draft
report = st.session_state.report
updated, blocks = render_water_draft(report, {{b.key: b for b in report.blocks}},
                                     {prefix!r}, lambda key, default: key)
st.session_state.report = updated
st.session_state.blocks = blocks
''')
    app.session_state.report = report
    return app


def test_water_draft_auto_shows_before_any_update_block_exists():
    """Eligible evidence alone offers the editable draft (#1543)."""
    report = _draft(sources=(_water_source(),), blocks=())
    app = _water_editor_app(report, "synthetic_water_no_block")
    app.run()
    assert not app.exception
    assert [widget.label for widget in app.text_area] == ["Review and edit draft"]
    assert "Glycol within range." in app.text_area[0].value
    # Nothing printable is created before an explicit Use action.
    assert _update(app.session_state.report) is None
    assert app.session_state.report.water_draft_review.text == app.text_area[0].value
    app.checkbox[0].check().run()
    next(button for button in app.button if button.label == "Use / replace update").click().run()
    assert not app.exception
    assert "Glycol within range." in _update(app.session_state.report).text


def test_water_candidate_text_survives_scope_change_but_approval_does_not():
    """Month/site/strategy change invalidates approval, never the wording."""
    prior = ResolvedBlock("water_monthly_update", "This month", text="Committed synthetic wording.")
    report = _draft(sources=(_water_source(),), blocks=(prior,))
    app = _water_editor_app(report, "synthetic_water_scope")
    app.run()
    app.text_area[0].set_value("Edited candidate wording.").run()
    app.checkbox[0].check().run()
    assert app.session_state.report.water_draft_review.approved
    moved = replace(app.session_state.report, period=ReportPeriod(2026, 12))
    app.session_state.report = moved
    app.run()
    assert not app.exception
    assert app.text_area[0].value == "Edited candidate wording."
    assert app.session_state.report.water_draft_review.text == "Edited candidate wording."
    assert not app.session_state.report.water_draft_review.approved
    assert next(button for button in app.button
                if button.label == "Use / replace update").disabled
    assert _update(app.session_state.report) == prior


def test_water_add_control_keeps_committed_wording_and_citations():
    """Add appends reviewed wording; Replace-only retirement never applies."""
    source_a = _water_source()
    proposal_a = propose_water_update(_draft(sources=(source_a,)))
    applied = apply_water_draft(_draft(sources=(source_a,)), proposal_a.text, proposal_a.references)
    source_b = _water_source(id="b" * 64, sha256="b" * 64, vendor="Synthetic Water B",
                             findings="New synthetic result.", out_of_limit="", actions="",
                             follow_ups="", recommendations="",
                             page_texts=("Site: Synthetic North\nNew synthetic result.",))
    report = replace(applied, sources=(source_b,))
    app = _water_editor_app(report, "synthetic_water_add")
    app.run()
    assert not app.exception
    assert "New synthetic result." in app.text_area[0].value
    app.checkbox[0].check().run()
    next(button for button in app.button if button.label == "Add to update").click().run()
    assert not app.exception
    block = _update(app.session_state.report)
    assert proposal_a.text in block.text and "New synthetic result." in block.text
    assert set(proposal_a.references) <= set(block.references)


def test_wrapped_water_sentences_are_drafted_complete_not_truncated():
    """PDF line wraps must not cut drafted sentences off mid-thought."""
    page = ("Site: Synthetic North\n"
            "Findings: Glycol is within range but the\n"
            "concentration in loop 2 is trending low and it is\n"
            "recommended that the feed pump be inspected.\n"
            "Conductivity in loop 2 is\n"
            "above limit this month.\n"
            "Out of range: Chloride above limit in loop 1.\n")
    source = _water_source(
        findings="Findings: Glycol is within range but the",
        out_of_limit="Conductivity in loop 2 is",
        follow_ups="", actions="", recommendations="",
        page_texts=(page,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    assert ("Glycol is within range but the concentration in loop 2 is "
            "trending low and it is recommended that the feed pump be "
            "inspected.") in proposal.text
    assert "Conductivity in loop 2 is above limit this month." in proposal.text
    for line in proposal.text.splitlines():
        assert not line.rstrip().endswith(("but the", "it is", "loop 2 is")), line


def test_dangling_water_fragment_without_continuation_is_not_drafted():
    page = ("Site: Synthetic North\n"
            "Findings: Glycol is within range but the\n"
            "Out of range: Chloride above limit in loop 1.\n")
    source = _water_source(
        findings="Findings: Glycol is within range but the",
        out_of_limit="", follow_ups="", actions="", recommendations="",
        page_texts=(page,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    assert "but the" not in proposal.text
    assert "Chloride above limit in loop 1." in proposal.text


def test_complete_sentence_ending_in_dangling_word_is_kept():
    page = "Site: Synthetic North\nFindings: The dosing pump was switched on.\n"
    source = _water_source(
        findings="The dosing pump was switched on.",
        out_of_limit="", follow_ups="", actions="", recommendations="",
        page_texts=(page,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    assert "The dosing pump was switched on." in proposal.text


def test_field_continuation_from_unselected_page_is_not_cited_to_selected():
    north = "Site: Synthetic North\nFindings: Glycol is within range but the\n"
    south = "Site: Synthetic South\nobserved south loop failed.\n"
    source = _water_source(
        findings="Findings: Glycol is within range but the\nobserved south loop failed.",
        out_of_limit="", follow_ups="", actions="", recommendations="",
        page_texts=(north, south), selected_pages=(1,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is None or "south loop" not in proposal.text


def test_legacy_fill_with_printed_label_is_not_cleared():
    from app.monthly_report_model import ResolvedBlock
    from app.monthly_report_water_update import _AUTO_PAGE, _MARKER, _digest, auto_water_update
    page = "Site: Synthetic North\nFindings: Glycol within range.\n"
    source = _water_source(
        findings="Findings: Glycol within range.",
        out_of_limit="", follow_ups="", actions="", recommendations="",
        page_texts=(page,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    # Legacy writer printed both the labeled field copy and the page copy.
    legacy_text = proposal.text + "\n- Findings: Glycol within range."
    block = ResolvedBlock(
        "water_monthly_update", "This month", text=legacy_text,
        references=(_MARKER + _digest(legacy_text), *proposal.references,
                    *(_AUTO_PAGE + r for r in proposal.references)))
    filled = _draft(sources=(source,), blocks=(block,))
    assert auto_water_update(filled) == filled


def test_legacy_fill_with_unpunctuated_physical_lines_is_not_cleared():
    from app.monthly_report_model import ResolvedBlock
    from app.monthly_report_water_update import _AUTO_PAGE, _MARKER, _digest, auto_water_update
    page = ("Site: Synthetic North\n"
            "Findings: Glycol within range\n"
            "conductivity above limit\n")
    source = _water_source(
        findings="", out_of_limit="", follow_ups="", actions="",
        recommendations="", page_texts=(page,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    # Legacy writer drafted each physical line as its own bullet; the new
    # line merging must not retroactively unsupported that saved wording.
    heading = proposal.text.splitlines()[0]
    legacy_text = (heading + "\n- Glycol within range"
                   "\n- conductivity above limit")
    block = ResolvedBlock(
        "water_monthly_update", "This month", text=legacy_text,
        references=(_MARKER + _digest(legacy_text), *proposal.references,
                    *(_AUTO_PAGE + r for r in proposal.references)))
    filled = _draft(sources=(source,), blocks=(block,))
    assert auto_water_update(filled) == filled


def test_pricing_split_across_wrapped_lines_is_not_drafted():
    """Fragments safe alone can join into pricing; recheck completed text."""
    page = ("Site: Synthetic North\n"
            "Findings: The estimated repair cost is\n"
            "500.\n"
            "Out of range: Chloride above limit in loop 1.\n")
    source = _water_source(
        findings="Findings: The estimated repair cost is\n500.",
        out_of_limit="", follow_ups="", actions="", recommendations="",
        page_texts=(page,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    assert "repair cost" not in proposal.text
    assert "500" not in proposal.text
    assert "Chloride above limit in loop 1." in proposal.text


def test_completed_observation_cites_page_supplying_continuation():
    """Same first line on two pages: cite only the page completing it."""
    page1 = ("Site: Synthetic North\n"
             "Findings: Glycol is within range but the\n")
    page2 = ("Site: Synthetic North\n"
             "Findings: Glycol is within range but the\n"
             "feed pump failed.\n")
    source = _water_source(
        findings="Findings: Glycol is within range but the",
        out_of_limit="", follow_ups="", actions="", recommendations="",
        page_texts=(page1, page2), selected_pages=(1, 2))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    assert "Glycol is within range but the feed pump failed." in proposal.text
    assert any(ref.startswith("a" * 64 + ":2:") for ref in proposal.references)
    assert not any(ref.startswith("a" * 64 + ":1:") for ref in proposal.references)


def test_safe_observation_after_pricing_or_contact_line_is_kept():
    """A pricing/contact line is a boundary, not a wrap predecessor."""
    page = ("Site: Synthetic North\n"
            "Repair cost: $500\n"
            "conductivity above limit in loop 2.\n"
            "Email: tech@example.com\n"
            "chloride above limit in loop 1.\n")
    source = _water_source(
        findings="", out_of_limit="", follow_ups="", actions="",
        recommendations="", page_texts=(page,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    assert "conductivity above limit in loop 2." in proposal.text
    assert "chloride above limit in loop 1." in proposal.text
    assert "$500" not in proposal.text
    assert "tech@example.com" not in proposal.text


def test_nonadjacent_field_actions_are_not_lost_to_unverified_merge():
    """Lowercase next action merged in field but not adjacent on page."""
    page = ("Site: Synthetic North\n"
            "Inspected loop 1\n"
            "pH: 8\n"
            "repaired feed pump\n")
    source = _water_source(
        findings="", out_of_limit="", follow_ups="",
        actions="Inspected loop 1\nrepaired feed pump", recommendations="",
        page_texts=(page,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    assert "Inspected loop 1" in proposal.text
    assert "repaired feed pump" in proposal.text


def test_receiptless_legacy_fill_with_printed_label_is_not_cleared():
    from app.monthly_report_water_update import _MARKER, _digest, auto_water_update
    page = "Site: Synthetic North\nFindings: Glycol within range.\n"
    source = _water_source(
        findings="Findings: Glycol within range.",
        out_of_limit="", follow_ups="", actions="", recommendations="",
        page_texts=(page,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    # Parent writer printed both copies (field copy first); no receipts.
    heading = proposal.text.splitlines()[0]
    legacy_text = (heading + "\n- Findings: Glycol within range."
                   "\n- Glycol within range.")
    block = ResolvedBlock(
        "water_monthly_update", "This month", text=legacy_text,
        references=(_MARKER + _digest(legacy_text),))
    filled = _draft(sources=(source,), blocks=(block,))
    assert auto_water_update(filled) == filled
    # Evidence gone: receipt-less fill still withdraws.
    withdrawn = auto_water_update(replace(filled, sources=()))
    assert not _update(withdrawn).text


def test_observation_ending_in_equipment_identifier_is_kept():
    """'loop A' ends in an identifier, not the article 'a'."""
    page = ("Site: Synthetic North\n"
            "Findings: Conductivity above limit in loop A\n"
            "Recommendation: Re-test loop A.\n")
    source = _water_source(
        findings="Findings: Conductivity above limit in loop A",
        out_of_limit="", follow_ups="", actions="", recommendations="",
        page_texts=(page,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    assert "Conductivity above limit in loop A" in proposal.text


def test_unpunctuated_phrasal_verb_ending_is_kept():
    """'switched on' without a period is complete, not truncated."""
    page = "Site: Synthetic North\nFindings: The dosing pump was switched on\n"
    source = _water_source(
        findings="The dosing pump was switched on",
        out_of_limit="", follow_ups="", actions="", recommendations="",
        page_texts=(page,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    assert "The dosing pump was switched on" in proposal.text


def test_genuinely_dangling_on_ending_is_not_drafted():
    page = ("Site: Synthetic North\n"
            "Findings: The dosing schedule is based on\n"
            "Out of range: Chloride above limit in loop 1.\n")
    source = _water_source(
        findings="Findings: The dosing schedule is based on",
        out_of_limit="", follow_ups="", actions="", recommendations="",
        page_texts=(page,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    assert "based on" not in proposal.text
    assert "Chloride above limit in loop 1." in proposal.text


def test_blank_line_paragraph_boundary_stops_page_joining():
    """A separate pricing paragraph must not consume a safe result."""
    page = ("Site: Synthetic North\n"
            "Results: All loops within range\n"
            "\n"
            "repair cost is\n"
            "500.\n")
    source = _water_source(
        findings="", out_of_limit="", follow_ups="", actions="",
        recommendations="", page_texts=(page,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    assert "All loops within range" in proposal.text
    assert "500" not in proposal.text


def test_blank_line_stops_field_completion_from_page():
    """Continuation after a paragraph break does not complete a fragment."""
    page = ("Site: Synthetic North\n"
            "Findings: Glycol is within range but the\n"
            "\n"
            "feed pump failed.\n")
    source = _water_source(
        findings="Findings: Glycol is within range but the",
        out_of_limit="", follow_ups="", actions="", recommendations="",
        page_texts=(page,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    assert "but the feed pump" not in proposal.text
    assert "feed pump failed." in proposal.text


def test_complete_finding_after_unselected_dangling_fragment_is_kept():
    """A rejected join must not swallow the next anchored finding."""
    selected = "Site: Synthetic North\nBoth loops were sampled.\n"
    unselected = "Site: Synthetic North\nFindings: Glycol is within range but the\n"
    source = _water_source(
        findings="Findings: Glycol is within range but the\nBoth loops were sampled.",
        out_of_limit="", follow_ups="", actions="", recommendations="",
        page_texts=(selected, unselected), selected_pages=(1,))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    assert "Both loops were sampled." in proposal.text
    assert "but the" not in proposal.text
    assert any(ref.startswith("a" * 64 + ":1:") for ref in proposal.references)
    assert not any(ref.startswith("a" * 64 + ":2:") for ref in proposal.references)


def _drafted(page, *, findings=""):
    source = _water_source(findings=findings, out_of_limit="", follow_ups="", actions="",
                           recommendations="", page_texts=("Site: Synthetic North\n" + page,))
    proposal = propose_water_update(_draft(sources=(source,)))
    return [] if proposal is None else [line[2:] for line in proposal.text.splitlines()[1:]]


@pytest.mark.parametrize("from_field", [False, True], ids=["page", "field"])
@pytest.mark.parametrize("result", [
    "Leaks detected: no", "Biological growth observed? No", "Heat trace: on", "Scale or corrosion, yes/no",
    "The blowdown setpoint was left as is", "The glycol level is where it should be", "The heater was kept on",
    "The low alarm came on", "Both feed pumps are in", "The lead pump was switched over", "Keep the heat trace on",
    "No growth was found in or around it", "The spare pump is on stand by", "Conductivity was above limit before then",
])
def test_a_complete_result_without_a_period_is_kept_and_stays_apart_from_the_next_line(result, from_field):
    page = f"Findings: {result}\nThe tower basin was cleaned.\n"
    assert _drafted(page, findings=result if from_field else "") == [result]
    assert _drafted(f"Findings: {result}\n", findings=result if from_field else "") == [result]


@pytest.mark.parametrize("fragment,rest", [
    ("Glycol is trending low and it is", "Recommended to top it off."),
    ("The level was low because it", "Drained overnight."), ("Samples were taken during", "The October visit."),
    ("The dosing schedule is based on", "ORP control."), ("The coupon rack was put in place on", "Loop 2."),
    ("The feed was left at a setting based on", "The last test."), ("Hardness was not", "Tested."),
    ("Follow up with", "The Synthetic Water lab."), ("The bypass must", "Stay shut."),
])
def test_an_unfinished_line_is_completed_from_the_next_one_or_left_out(fragment, rest):
    assert _drafted(f"Findings: {fragment}\n{rest}\n") == [f"{fragment} {rest}"]
    assert _drafted(f"Findings: {fragment}\n") == []


def test_a_result_that_starts_with_ph_is_not_run_into_the_one_before_it():
    page = ("Findings: Conductivity 2,400 uS above limit\n"
            "pH 9.6 above limit\n"
            "The inhibitor is within range but the\n"
            "pH is above limit.\n")
    assert _drafted(page) == ["Conductivity 2,400 uS above limit", "pH 9.6 above limit",
                              "The inhibitor is within range but the pH is above limit."]
