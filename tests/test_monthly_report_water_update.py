"""The Water section's monthly update follows this month's vendor report."""
from dataclasses import replace

from app.monthly_report_model import (
    Facility, ReportDraft, ReportPeriod, ReportProfile, ReportSource, ResolvedBlock,
)
from app.monthly_report_water_update import auto_water_update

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


def test_current_month_report_fills_the_blank_update():
    draft = auto_water_update(_draft(sources=(_water_source(),)))
    block = _update(draft)
    assert block is not None and block.source == "This month"
    assert "Synthetic Water Co" in block.text
    assert "Glycol within range." in block.text
    assert "Out of range: Conductivity above limit in loop 2." in block.text
    assert "Follow-up: Re-test loop 2 next visit." in block.text
    assert "Sampled both loops." in block.text
    assert any(r.startswith("water-auto:v1:") for r in block.references)


def test_fill_is_idempotent_and_never_touches_operator_wording():
    filled = auto_water_update(_draft(sources=(_water_source(),)))
    assert auto_water_update(filled) == filled
    own = _draft(sources=(_water_source(),),
                 blocks=(ResolvedBlock("water_monthly_update", "This month",
                                       text="Synthetic operator's own wording."),))
    assert auto_water_update(own) == own


def test_edited_fill_and_deliberate_clear_are_left_alone():
    source = _water_source()
    filled = auto_water_update(_draft(sources=(source,)))
    edited = replace(filled, blocks=tuple(
        replace(b, text=b.text + "\n\nSynthetic operator addition.") if b.key == "water_monthly_update" else b
        for b in filled.blocks))
    assert auto_water_update(edited) == edited
    cleared = replace(filled, blocks=tuple(
        replace(b, text="") if b.key == "water_monthly_update" else b for b in filled.blocks))
    assert auto_water_update(cleared) == cleared


def test_other_months_and_other_classifications_do_not_fill():
    stale = _water_source(service_month="2026-10", service_date="")
    vendor = _water_source(classification="Vendor service")
    undated = _water_source(service_month="", service_date="")
    assert auto_water_update(_draft(sources=(stale, vendor, undated))) == _draft(sources=(stale, vendor, undated))
    by_date = _water_source(service_month="", service_date="2026-11-12")
    assert _update(auto_water_update(_draft(sources=(by_date,)))) is not None


def test_new_report_refreshes_only_an_untouched_fill():
    first = _water_source()
    second = _water_source(id="b" * 64, vendor="Synthetic Water Co Two",
                           findings="Second visit findings.", page_texts=("Second visit findings.",))
    filled = auto_water_update(_draft(sources=(first,)))
    refreshed = auto_water_update(replace(filled, sources=(first, second)))
    text = _update(refreshed).text
    assert "Synthetic Water Co" in text and "Synthetic Water Co Two" in text
    assert "Second visit findings." in text


def test_prices_and_private_contacts_stay_out():
    source = _water_source(
        findings="All readings fine.\nQuote amount: $1,250 for chemicals.",
        follow_ups="Call 202-555-0187 about the loop.",
        out_of_limit="", actions="", page_texts=("All readings fine.",))
    block = _update(auto_water_update(_draft(sources=(source,))))
    assert "All readings fine." in block.text
    assert "$1,250" not in block.text
    assert "202-555-0187" not in block.text


def test_mixed_water_sources_only_use_selected_site_and_unambiguous_period():
    good = _water_source(facility="north", findings="North loop was stable.",
                         page_texts=("Site: Synthetic North\nNorth loop was stable.",))
    foreign = _water_source(id="b" * 64, facility="south", findings="South loop fault.",
                            page_texts=("Site: Synthetic South\nSouth loop fault.",))
    conflict = _water_source(id="c" * 64, facility="north", service_date="2026-10-15",
                             findings="October loop fault.", page_texts=("October loop fault.",))
    unknown = _water_source(id="d" * 64, facility="", findings="Unknown loop fault.",
                            page_texts=("Unknown loop fault.",))
    result = auto_water_update(_draft(sources=(foreign, conflict, unknown, good)))
    block = _update(result)
    assert "North loop was stable." in block.text
    assert "loop fault." not in block.text
    assert any(ref.startswith(good.id + ":1:") for ref in block.references)


def test_withdrawal_clears_untouched_fill_and_future_eligible_sources_can_refill():
    source = _water_source(facility="north",
                           page_texts=("Site: Synthetic North\nGlycol within range.",))
    filled = auto_water_update(_draft(sources=(source,)))
    assert "Glycol within range." in _update(filled).text
    withdrawn = auto_water_update(replace(filled, sources=()))
    assert not _update(withdrawn).text and not _update(withdrawn).references
    assert _update(auto_water_update(replace(withdrawn, sources=(source,)))).text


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
    block = _update(auto_water_update(_draft(sources=(source,))))
    assert "North-only result." in block.text
    assert "South-only result." not in block.text
    assert "Deliberately excluded result." not in block.text
    assert any(ref.startswith(source.id + ":2:") for ref in block.references)
    assert not any(ref.startswith(source.id + ":1:") for ref in block.references)


def test_water_never_promotes_a_finding_that_is_only_a_fragment_of_negation():
    source = _water_source(findings="Water was safe.", actions="", out_of_limit="", follow_ups="",
                           page_texts=("No evidence Water was safe.",))
    assert _update(auto_water_update(_draft(sources=(source,)))) is None
