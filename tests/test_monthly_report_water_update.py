"""Water drafting follows this month's vendor report, reviewed before use.

Owner decision (Evan, 2026-12-11): the tool drafts the update from the
water PDF for human review. Drafting proposes; only an explicit use action
publishes. Legacy untouched auto-fills are retained or withdrawn, never refreshed.
"""
from dataclasses import replace

import pytest

from app.monthly_report_content_policy import page_fingerprint

from app.monthly_report_model import (
    Facility, ReportDraft, ReportPeriod, ReportProfile, ReportSource, ResolvedBlock,
)
from app.monthly_report_water_update import (
    _AUTO_PAGE, _MARKER, _digest, apply_water_draft, auto_water_update,
    propose_water_update,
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
        page_texts=("Site: Synthetic North\nGlycol within range.\nConductivity above limit in loop 2.\n"
                    "Re-test loop 2 next visit.\nSampled both loops.",), selected_pages=(1,))
    return replace(base, **changes)


def _update(draft):
    return next((b for b in draft.blocks if b.key == "water_monthly_update"), None)


def _legacy_fill(draft):
    """A pre-decision untouched auto-fill, as an older save would carry it."""
    proposal = propose_water_update(draft)
    block = ResolvedBlock(
        "water_monthly_update", "This month", text=proposal.text,
        references=(_MARKER + _digest(proposal.text), *proposal.references,
                    *(_AUTO_PAGE + r for r in proposal.references)))
    return replace(draft, blocks=(block,))


def test_current_month_report_proposes_a_draft_without_publishing():
    draft = _draft(sources=(_water_source(),))
    proposal = propose_water_update(draft)
    assert proposal is not None
    assert "Synthetic Water Co" in proposal.text
    assert "Glycol within range." in proposal.text
    assert "Out of range: Conductivity above limit in loop 2." in proposal.text
    assert "Follow-up: Re-test loop 2 next visit." in proposal.text
    assert "Sampled both loops." in proposal.text
    assert any(ref.startswith("a" * 64 + ":1:") for ref in proposal.references)
    assert _update(draft) is None
    assert auto_water_update(draft) == draft


def test_proposal_is_idempotent_and_never_touches_operator_wording():
    draft = _draft(sources=(_water_source(),))
    assert propose_water_update(draft) == propose_water_update(draft)
    own = _draft(sources=(_water_source(),),
                 blocks=(ResolvedBlock("water_monthly_update", "This month",
                                       text="Synthetic operator's own wording."),))
    assert auto_water_update(own) == own
    applied = apply_water_draft(draft, propose_water_update(draft).text,
                                propose_water_update(draft).references)
    assert propose_water_update(applied) is None


def test_edited_legacy_fill_and_deliberate_clear_are_left_alone():
    source = _water_source()
    filled = _legacy_fill(_draft(sources=(source,)))
    edited = replace(filled, blocks=tuple(
        replace(b, text=b.text + "\n\nSynthetic operator addition.") if b.key == "water_monthly_update" else b
        for b in filled.blocks))
    assert auto_water_update(edited) == edited
    cleared = replace(filled, blocks=tuple(
        replace(b, text="") if b.key == "water_monthly_update" else b for b in filled.blocks))
    assert auto_water_update(cleared) == cleared


def test_other_months_and_other_classifications_do_not_draft():
    stale = _water_source(service_month="2026-10", service_date="")
    vendor = _water_source(classification="Vendor service")
    undated = _water_source(service_month="", service_date="")
    assert propose_water_update(_draft(sources=(stale, vendor, undated))) is None
    by_date = _water_source(service_month="", service_date="2026-11-12")
    assert propose_water_update(_draft(sources=(by_date,))) is not None


def test_new_report_offers_a_proposal_without_refreshing_legacy_printable_text():
    first = _water_source()
    second = _water_source(id="b" * 64, vendor="Synthetic Water Co Two",
                           findings="Second visit findings.", page_texts=("Second visit findings.",))
    filled = _legacy_fill(_draft(sources=(first,)))
    with_new_report = replace(filled, sources=(first, second))
    assert auto_water_update(with_new_report) == with_new_report
    assert "Second visit findings." not in _update(with_new_report).text
    proposal = propose_water_update(with_new_report)
    assert "Second visit findings." in proposal.text
    assert "Synthetic Water Co" in proposal.text and "Synthetic Water Co Two" in proposal.text
    withdrawn = auto_water_update(replace(filled, sources=(second,)))
    assert _update(withdrawn).text == ""
    assert "Second visit findings." in propose_water_update(withdrawn).text
    # A reviewed/applied draft is operator-owned and never refreshed.
    proposal = propose_water_update(_draft(sources=(first,)))
    applied = apply_water_draft(_draft(sources=(first,)), proposal.text, proposal.references)
    assert _update(auto_water_update(replace(applied, sources=(first, second)))).text == proposal.text


def test_prices_and_private_contacts_stay_out():
    source = _water_source(
        findings="All readings fine.\nQuote amount: $1,250 for chemicals.",
        follow_ups="Call 202-555-0187 about the loop.",
        out_of_limit="", actions="", page_texts=("All readings fine.",))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert "All readings fine." in proposal.text
    assert "$1,250" not in proposal.text
    assert "202-555-0187" not in proposal.text


def test_mixed_water_sources_only_use_selected_site_and_unambiguous_period():
    good = _water_source(facility="north", findings="North loop was stable.",
                         page_texts=("Site: Synthetic North\nNorth loop was stable.",))
    foreign = _water_source(id="b" * 64, facility="south", findings="South loop fault.",
                            page_texts=("Site: Synthetic South\nSouth loop fault.",))
    conflict = _water_source(id="c" * 64, facility="north", service_date="2026-10-15",
                             findings="October loop fault.", page_texts=("October loop fault.",))
    unknown = _water_source(id="d" * 64, facility="", findings="Unknown loop fault.",
                            page_texts=("Unknown loop fault.",))
    proposal = propose_water_update(_draft(sources=(foreign, conflict, unknown, good)))
    assert "North loop was stable." in proposal.text
    assert "loop fault." not in proposal.text
    assert any(ref.startswith(good.id + ":1:") for ref in proposal.references)


def test_withdrawal_clears_untouched_legacy_fill_and_drafting_can_reoffer():
    source = _water_source(facility="north",
                           page_texts=("Site: Synthetic North\nGlycol within range.",))
    filled = _legacy_fill(_draft(sources=(source,)))
    assert "Glycol within range." in _update(filled).text
    withdrawn = auto_water_update(replace(filled, sources=()))
    assert not _update(withdrawn).text and not _update(withdrawn).references
    assert propose_water_update(replace(withdrawn, sources=(source,))) is not None


def test_water_does_not_draft_from_an_excluded_or_foreign_page():
    from app.monthly_report_content_policy import page_fingerprint

    source = _water_source(facility="north", page_texts=(
        "Site: Synthetic South\nSouth-only result.",
        "Site: Synthetic North\nNorth-only result.",
        "Site: Synthetic North\nDeliberately excluded result.",
    ), selected_pages=(1, 2, 3), findings=(
        "South-only result.\nNorth-only result.\nDeliberately excluded result."
    ))
    source = replace(source, client_page_exclusions=((3, page_fingerprint(source, 3)),))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert "North-only result." in proposal.text
    assert "South-only result." not in proposal.text
    assert "Deliberately excluded result." not in proposal.text
    assert any(ref.startswith(source.id + ":2:") for ref in proposal.references)
    assert not any(ref.startswith(source.id + ":1:") for ref in proposal.references)


def test_water_never_promotes_a_finding_that_is_only_a_fragment_of_negation():
    source = _water_source(findings="Water was safe.", actions="", out_of_limit="", follow_ups="",
                           page_texts=("No evidence Water was safe.",))
    assert propose_water_update(_draft(sources=(source,))) is None


@pytest.mark.parametrize("change", ["caption", "review"])
def test_legacy_wording_survives_cited_source_metadata_edits(change):
    source = _water_source()
    filled = _legacy_fill(_draft(sources=(source,)))
    if change == "caption":
        changed = replace(source, captions=((1, "Synthetic equipment caption"),))
    else:
        changed = replace(source, client_page_reviews=((1, page_fingerprint(source, 1)),))
    assert changed.fingerprint != source.fingerprint
    second = _water_source(id="b" * 64, sha256="b" * 64, vendor="Second synthetic report",
                           findings="New observation.", page_texts=("New observation.",))
    draft = replace(filled, sources=(changed, second))
    assert auto_water_update(draft) == draft
    assert "New observation." in propose_water_update(draft).text
    assert "New observation." not in _update(draft).text


@pytest.mark.parametrize("change", ["excluded", "page-moved", "new-original", "prose", "ambiguous"])
def test_legacy_wording_withdraws_without_exact_original_page_support(change):
    source = _water_source()
    filled = _legacy_fill(_draft(sources=(source,)))
    if change == "excluded":
        changed = (replace(source, client_page_exclusions=((1, page_fingerprint(source, 1)),)),)
    elif change == "page-moved":
        changed = (replace(source, page_texts=("", *source.page_texts), selected_pages=(2,)),)
    elif change == "new-original":
        changed = (replace(source, id="b" * 64, sha256="b" * 64),)
    elif change == "prose":
        changed = (replace(source, page_texts=("Site: Synthetic North\nFindings: Unchanged pressure.",)),)
    else:
        revised = replace(source, captions=((1, "Synthetic caption"),))
        changed = (revised, revised)
    result = auto_water_update(replace(filled, sources=changed))
    assert not _update(result).text and not _update(result).references


def test_new_anchored_detail_is_proposed_without_erasing_supported_legacy_text():
    initial = _water_source(page_texts=(
        "Site: Synthetic North\nGlycol within range.\nConductivity above limit in loop 2.\n"
        "Re-test loop 2 next visit.\nSampled both loops.\nInspect the synthetic strainer.",))
    filled = _legacy_fill(_draft(sources=(initial,)))
    changed = replace(initial, recommendations="Inspect the synthetic strainer.")
    draft = replace(filled, sources=(changed,))
    assert auto_water_update(draft) == draft
    assert "Inspect the synthetic strainer." not in _update(draft).text
    assert "Inspect the synthetic strainer." in propose_water_update(draft).text


def _same_heading_originals():
    north = "Inspection of the supply loop was recorded."
    south = "Inspection of the return loop was recorded."
    extra = "Inspect the synthetic strainer."
    text = "\n".join(("Site: Synthetic North", north, south, extra))
    first = _water_source(findings=north, page_texts=(text,), out_of_limit="", follow_ups="", actions="")
    second = replace(first, id="b" * 64, sha256="b" * 64, findings=south)
    return first, second, extra


def test_same_heading_addition_uses_legacy_original_order_after_upload_reorder():
    first, second, extra = _same_heading_originals()
    filled = _legacy_fill(_draft(sources=(first, second)))
    source_changes = (second, replace(first, recommendations=extra))
    draft = replace(filled, sources=source_changes)
    assert auto_water_update(draft) == draft
    assert extra not in _update(draft).text
    proposal = propose_water_update(draft)
    assert extra in proposal.text
    accepted = apply_water_draft(draft, proposal.text, proposal.references)
    assert extra in _update(accepted).text


def test_same_heading_cannot_reassign_legacy_findings_to_another_cited_original():
    first, second, _ = _same_heading_originals()
    filled = _legacy_fill(_draft(sources=(first, second)))
    # The two immutable pages both contain the same two lines, but each
    # source's extracted finding changes. A matcher that sorts by heading
    # or bullet text would silently let the other original replace its proof.
    updated = replace(filled, sources=(replace(first, findings=second.findings),
                                       replace(second, findings=first.findings)))
    assert not _update(auto_water_update(updated)).text
    assert propose_water_update(updated).text != _update(filled).text


def test_interleaved_legacy_original_receipts_cannot_authorize_additive_fallback():
    first, second, extra = _same_heading_originals()
    another = "The inspection record was signed."
    first = replace(first, findings="\n".join((first.findings, another)),
                    selected_pages=(1, 2), page_texts=(*first.page_texts, another))
    filled = _legacy_fill(_draft(sources=(first, second)))
    updated = replace(filled, sources=(replace(first, recommendations=extra), second))
    assert auto_water_update(updated) == updated
    block = _update(updated)
    first_page_two = next(ref for ref in block.references if ref.startswith(_AUTO_PAGE + first.id + ":2:"))
    # Every referenced page is still valid; only the legacy receipt ordering is corrupt.
    ambiguous = replace(block, references=(*(ref for ref in block.references if ref != first_page_two), first_page_two))
    assert not _update(auto_water_update(replace(updated, blocks=(ambiguous,)))).text


def test_proposal_length_cap_does_not_withdraw_supported_cited_legacy_wording():
    from app.monthly_report_water_update import _MAX_COMPOSED

    original = "Recorded synthetic observation " + "x" * 5880
    addition = "Inspect the synthetic strainer during the next visit " + "y" * 140
    source = _water_source(findings=original, out_of_limit="", follow_ups="", actions="",
                           page_texts=("\n".join(("Site: Synthetic North", original, addition)),))
    filled = _legacy_fill(_draft(sources=(source,)))
    before = _update(filled)
    assert len(before.text) < _MAX_COMPOSED < len(before.text) + len(addition)
    draft = replace(filled, sources=(replace(source, recommendations=addition),))
    assert propose_water_update(draft) is None  # The existing display cap is unchanged.
    assert auto_water_update(draft) == draft


def test_redundant_proposal_citation_does_not_withdraw_eligible_original_page():
    first = "Recorded the supply observation."
    repeated = "Recorded the return observation."
    source = _water_source(findings=first, out_of_limit="", follow_ups="", actions="",
        page_texts=(f"Site: Synthetic North\n{first}\n{repeated}",
                    f"Site: Synthetic North\nFindings: {repeated}"), selected_pages=(1, 2))
    filled = _legacy_fill(_draft(sources=(source,)))
    before = _update(filled)
    assert any(ref.startswith(_AUTO_PAGE + source.id + ":2:") for ref in before.references)
    refreshed = replace(source, findings=f"{first}\n{repeated}")
    draft = replace(filled, sources=(refreshed,))
    assert auto_water_update(draft) == draft
    assert propose_water_update(draft) is None
    # A redundant page's explicit exclusion still requires rejecting the old receipt.
    excluded = replace(refreshed, client_page_exclusions=((2, page_fingerprint(refreshed, 2)),))
    assert not _update(auto_water_update(replace(draft, sources=(excluded,)))).text


def test_same_receipts_do_not_bypass_legacy_original_order_or_uniqueness():
    first, second, _ = _same_heading_originals()
    filled = _legacy_fill(_draft(sources=(first, second)))
    block = _update(filled)
    markers = tuple(ref for ref in block.references if ref.startswith(_AUTO_PAGE))
    normal = tuple(ref for ref in block.references if not ref.startswith(_AUTO_PAGE))
    assert auto_water_update(filled) == filled
    for invalid in (tuple(reversed(markers)), (*markers, markers[0])):
        corrupted = replace(filled, blocks=(replace(block, references=(*normal, *invalid)),))
        assert not _update(auto_water_update(corrupted)).text


@pytest.mark.parametrize(('prefix', 'field'), [
    ('Out of range: ', 'out_of_limit'),
    ('Follow-up: ', 'follow_ups'),
    ('Recommendation: ', 'recommendations'),
])
def test_legacy_duplicate_display_bullets_require_two_distinct_supported_keys(prefix, field):
    detail = 'Synthetic detail for the loop.'
    printable = f'{prefix}{detail}'
    source = _water_source(findings=printable, out_of_limit='', follow_ups='', actions='',
                           page_texts=(f'Site: Synthetic North\n{printable}\n{detail}',))
    source = replace(source, **{field: detail})
    filled = _legacy_fill(_draft(sources=(source,)))
    assert _update(filled).text.splitlines()[1:] == [f'- {printable}'] * 2
    assert auto_water_update(filled) == filled
    still_valid = replace(filled, sources=(replace(source, captions=((1, 'Changed synthetic caption'),)),))
    assert auto_water_update(still_valid) == still_valid
    # Multiple fields and repeated page labels with the same raw key do not
    # prove a second occurrence; here the exact prefixed finding was lost.
    withdrawn = replace(source, findings='', page_texts=(source.page_texts[0] + f'\n{printable}',))
    assert not _update(auto_water_update(replace(filled, sources=(withdrawn,)))).text


def test_legacy_duplicate_bullets_keep_both_cited_pages_when_proposal_is_capped():
    detail = 'Synthetic threshold reading ' + 'x' * 2850
    printable = 'Recommendation: ' + detail
    extra = 'Synthetic secondary inspection ' + 'y' * 360
    source = _water_source(findings=printable, recommendations=detail, out_of_limit='',
        follow_ups='', actions='', selected_pages=(1, 2),
        page_texts=(f'Site: Synthetic North\n{printable}', f'Site: Synthetic North\n{detail}\n{extra}'))
    filled = _legacy_fill(_draft(sources=(source,)))
    block = _update(filled)
    assert block.text.splitlines()[1:] == [f'- {printable}'] * 2
    assert sum(ref.startswith(_AUTO_PAGE) for ref in block.references) == 2
    revised = replace(source, follow_ups=extra)
    changed = replace(filled, sources=(revised,))
    assert propose_water_update(changed) is None
    assert auto_water_update(changed) == changed
    excluded = replace(revised, client_page_exclusions=((2, page_fingerprint(revised, 2)),))
    assert not _update(auto_water_update(replace(changed, sources=(excluded,)))).text


def test_legacy_different_display_bullets_cannot_spend_the_same_raw_key_twice():
    detail = 'Synthetic finding.'
    nested = 'Follow-up: ' + detail
    source = _water_source(findings=detail, follow_ups='', actions=nested,
        out_of_limit='', page_texts=(f'Site: Synthetic North\n{detail}\n{nested}',))
    filled = _legacy_fill(_draft(sources=(source,)))
    assert _update(filled).text.splitlines()[1:] == [f'- {detail}', f'- {nested}']
    # The labeled page can still display both spellings, but it no longer
    # independently supports the literal prefixed key used in the old group.
    revised = replace(source, actions='')
    assert not _update(auto_water_update(replace(filled, sources=(revised,)))).text


def test_pre_dedup_cited_writer_can_repeat_one_raw_line_from_distinct_fields():
    detail = 'Synthetic finding.'
    source = _water_source(findings=detail, actions=detail, follow_ups='', out_of_limit='',
                           page_texts=(f'Site: Synthetic North\n{detail}',))
    current_fixture = _legacy_fill(_draft(sources=(source,)))
    block = _update(current_fixture)
    # The first page-receipt writer appended findings and actions separately.
    text = block.text + f'\n- {detail}'
    old_block = replace(block, text=text, references=(
        _MARKER + _digest(text), *(r for r in block.references if not r.startswith(_MARKER))))
    old_draft = replace(current_fixture, blocks=(old_block,))
    assert auto_water_update(old_draft) == old_draft
    assert not _update(auto_water_update(replace(old_draft, sources=(replace(source, actions=''),)))).text
