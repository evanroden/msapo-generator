"""Old-period labels roll forward on import; real dated events are never edited."""
from dataclasses import replace

from app.monthly_report_checks import preflight
from app.monthly_report_model import BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, SectionSpec, synthetic_profiles
from app.monthly_report_period_roll import (
    auto_roll_imported_blocks, auto_roll_period_references, previous_period, roll_period_labels,
)

OCT, NOV = ReportPeriod(2026, 10), ReportPeriod(2026, 11)


def draft(text, key="activity_summary", period=NOV):
    section = SectionSpec("activity", "2", "Activity", (BlockSpec(key, "rich_text"),))
    block = ResolvedBlock(key, "This month", text=text)
    return ReportDraft(synthetic_profiles()[0], period, "Synthetic reviewer", (section,), (block,))


def test_labels_roll_forward():
    assert roll_period_labels("Report for October 2026.", OCT, NOV) == "Report for November 2026."
    assert roll_period_labels("Oct 2026 summary", OCT, NOV) == "Nov 2026 summary"
    assert roll_period_labels("Status as of 10/2026", OCT, NOV) == "Status as of 11/2026"
    assert roll_period_labels("OCTOBER results", OCT, NOV) == "NOVEMBER results"


def test_dated_events_other_months_and_since_are_untouched():
    for text in ("Pump serviced October 14, 2026.", "Pump serviced Oct 14th.", "Done on 2026-10-14.",
                 "Open since October.", "September 2026 results", "October 2025 results",
                 "A may issue; the march of time", "Part 10/2026-A"):
        assert roll_period_labels(text, OCT, NOV) == text


def test_year_rollover():
    assert roll_period_labels("December 2026", ReportPeriod(2026, 12), ReportPeriod(2027, 1)) == "January 2027"
    assert previous_period(ReportPeriod(2027, 1)) == ReportPeriod(2026, 12)


def test_import_rolls_labels_and_drops_earlier_dated_lines_with_no_prefix():
    d = draft("Summary for October 2026.\nChiller serviced September 16, 2026.\nBelt replaced October 14, 2026.\n"
              "Filter swap planned November 20, 2026.")
    out, summary = auto_roll_period_references(d)
    # Dated sections drop prior-month wording; they never rename it.
    assert out.blocks[0].text.splitlines() == ["Filter swap planned November 20, 2026."]
    assert "Historical context" not in out.blocks[0].text
    assert not any(c.code == "period" for c in preflight(out))
    assert summary.dropped_blocks == 1 and "Updated" in summary.note
    standing, _ = auto_roll_period_references(draft("Summary for October 2026.", key="proposals_notes"))
    assert standing.blocks[0].text == "Summary for November 2026."


def test_a_repeat_import_does_not_restore_dropped_lines():
    from app.monthly_report_period_items import apply_exclusions
    out, _ = auto_roll_period_references(draft("Chiller serviced September 16, 2026.\nSummary."))
    block = out.blocks[0]
    assert block.text.strip() == "Summary."
    again = replace(block, text="Chiller serviced September 16, 2026.\nSummary.")
    assert apply_exclusions(again, NOV).text.strip() == "Summary."


def test_a_line_mixing_earlier_and_current_dates_is_left_for_review():
    d = draft("Serviced September 16 and again November 2, 2026.")
    out, summary = auto_roll_period_references(d)
    assert out.blocks[0].text == d.blocks[0].text and not summary.note


def test_future_dates_prices_and_invalid_dates_still_need_review():
    d = draft("Reschedule for December 5, 2026.\nOctober 3, 2026 quote $4,200.\nSeen 9/31/2026.")
    out, summary = auto_roll_period_references(d)
    assert out.blocks[0].text == d.blocks[0].text and not summary.note
    assert any(c.code == "period" for c in preflight(out))


def test_ai_text_identity_and_omitted_blocks_are_not_edited():
    ai = replace(draft("October 2026 summary", key="proposals_notes").blocks[0], ai_written=True)
    omitted = replace(ai, ai_written=False, source="Omit")
    for block in (ai, omitted):
        out, summary = auto_roll_period_references(replace(draft(""), blocks=(block,)))
        assert out.blocks[0].text == "October 2026 summary" and not summary.note
    ident = draft("October 2026", key="report_identity")
    assert auto_roll_period_references(ident)[0].blocks[0].text == "October 2026"


def test_idempotent():
    d = draft("Summary for October 2026.")
    once, _ = auto_roll_period_references(d)
    twice, summary = auto_roll_period_references(once)
    assert twice.blocks[0].text == once.blocks[0].text and not summary.note


def test_only_imported_blocks_are_touched():
    d = draft("Summary for October 2026.", key="proposals_notes")
    other = ResolvedBlock("other_notes", "This month", text="October 2026 note by hand")
    d = replace(d, blocks=(*d.blocks, other))
    out = auto_roll_imported_blocks(d, {"proposals_notes"})
    assert out.blocks[0].text == "Summary for November 2026."
    assert out.blocks[1].text == "October 2026 note by hand"


def photo_draft(key, captions, period=NOV):
    section = SectionSpec("photos", "9", "Photos", (BlockSpec(key, "photos"),))
    block = ResolvedBlock(key, "This month",
                          asset_hashes=tuple(f"ph{n}" for n in range(len(captions))),
                          asset_captions=tuple(captions))
    return ReportDraft(synthetic_profiles()[0], period, "Synthetic reviewer", (section,), (block,))


def test_undated_progress_photo_clears_at_roll():
    rolled, _ = auto_roll_period_references(photo_draft("improvements", ["New roof section in place."]))
    assert rolled.blocks[0].asset_hashes == () and rolled.blocks[0].asset_captions == ()


def test_undated_pinned_photo_stays_at_roll():
    draft = photo_draft("cover_photo", ["Administration building."])
    rolled, _ = auto_roll_period_references(draft)
    assert rolled.blocks[0].asset_hashes == draft.blocks[0].asset_hashes


def test_dated_photo_outside_a_monthly_section_stays_at_roll():
    draft = photo_draft("cover_photo", ["Administration building, October 2026."])
    rolled, _ = auto_roll_period_references(draft)
    assert rolled.blocks[0].asset_hashes == draft.blocks[0].asset_hashes


def test_asset_reference_photo_stays_in_a_monthly_section(monkeypatch):
    import app.assets as assets
    monkeypatch.setattr(assets, "guess_asset_id",
                        lambda text, key: "EEA-CH-1-UNITY" if "CH-1" in (text or "") else None)
    draft = photo_draft("improvements", ["CH-1 nameplate reference.", "New roof section in place."])
    rolled, _ = auto_roll_period_references(draft)
    assert rolled.blocks[0].asset_hashes == ("ph0",)
    assert rolled.blocks[0].asset_captions == ("CH-1 nameplate reference.",)


def test_priced_caption_stays_for_review_at_roll():
    draft = photo_draft("improvements", ["New pump installed for $4,000."])
    rolled, _ = auto_roll_period_references(draft)
    assert rolled.blocks[0].asset_hashes == draft.blocks[0].asset_hashes
