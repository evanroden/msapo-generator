"""Old-period labels roll forward on import; real dated events are never edited."""
from dataclasses import replace

from app.monthly_report_checks import preflight
from app.monthly_report_model import BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, SectionSpec, synthetic_profiles
from app.monthly_report_period_roll import (
    auto_roll_imported_blocks, auto_roll_period_references, merge_period_checked_import,
    roll_period_labels,
)

OCT, NOV = ReportPeriod(2026, 10), ReportPeriod(2026, 11)


def draft(text, key="activity_summary", period=NOV):
    section = SectionSpec("activity", "2", "Activity", (BlockSpec(key, "rich_text"),))
    block = ResolvedBlock(key, "This month", text=text)
    return ReportDraft(synthetic_profiles()[0], period, "Synthetic reviewer", (section,), (block,))


def test_labels_roll_forward():
    assert roll_period_labels("Report for October 2026.", OCT, NOV) == "Report for November 2026."
    assert roll_period_labels("Reporting month: Oct 2026", OCT, NOV) == "Reporting month: Nov 2026"
    assert roll_period_labels("Reporting period: 10/2026", OCT, NOV) == "Reporting period: 11/2026"
    assert roll_period_labels("Report for OCTOBER", OCT, NOV) == "Report for NOVEMBER"


def test_dated_events_other_months_and_since_are_untouched():
    for text in ("Pump serviced October 14, 2026.", "Pump serviced Oct 14th.", "Done on 2026-10-14.",
                 "Open since October.", "September 2026 results", "October 2025 results",
                 "A may issue; the march of time", "Part 10/2026-A"):
        assert roll_period_labels(text, OCT, NOV) == text


def test_year_rollover():
    assert roll_period_labels("Report for December 2026", ReportPeriod(2026, 12),
                              ReportPeriod(2027, 1)) == "Report for January 2027"
    assert roll_period_labels("Report for Dec", ReportPeriod(2026, 12), ReportPeriod(2027, 1)) == "Report for Jan 2027"


def test_import_rolls_labels_and_drops_earlier_dated_lines_with_no_prefix():
    d = draft("Summary for October 2026.\nChiller serviced September 16, 2026.\nBelt replaced October 14, 2026.\n"
              "Filter swap planned November 20, 2026.")
    out, summary = auto_roll_period_references(d, OCT)
    assert out.blocks[0].text.splitlines() == ["Summary for November 2026.", "Filter swap planned November 20, 2026."]
    assert "Historical context" not in out.blocks[0].text
    assert not any(c.code == "period" for c in preflight(out))
    assert summary.rolled_blocks == 1 and summary.dropped_blocks == 1 and "Updated" in summary.note


def test_a_repeat_import_does_not_restore_dropped_lines():
    from app.monthly_report_period_items import apply_exclusions
    out, _ = auto_roll_period_references(draft("Chiller serviced September 16, 2026.\nSummary."))
    block = out.blocks[0]
    assert block.text.strip() == "Summary."
    again = replace(block, text="Chiller serviced September 16, 2026.\nSummary.")
    assert apply_exclusions(again, NOV).text.strip() == "Summary."


def test_a_line_mixing_earlier_and_current_dates_is_left_for_review():
    d = draft("Serviced September 16 and again November 2, 2026.")
    out, summary = auto_roll_period_references(d, OCT)
    assert out.blocks[0].text == d.blocks[0].text and not summary.note


def test_future_dates_prices_and_invalid_dates_still_need_review():
    d = draft("Reschedule for December 5, 2026.\nOctober 3, 2026 quote $4,200.\nSeen 9/31/2026.")
    out, summary = auto_roll_period_references(d, OCT)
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
    once, _ = auto_roll_period_references(d, OCT)
    twice, summary = auto_roll_period_references(once)
    assert twice.blocks[0].text == once.blocks[0].text and not summary.note


def merge(current, incoming, previous=None, source=OCT):
    return merge_period_checked_import(current, incoming, previous, source_period=source,
                                       verified=True, cover_choice_explicit=False)


def test_only_new_imported_text_is_touched_even_in_same_key():
    saved = "Summary for October 2026.\nOperator verified new site notes in November 2026."
    incoming = draft("Report for October 2026.\nOn 14 October 2026 the pump was serviced.")
    current = draft(saved)
    out = merge(current, incoming)
    assert out.blocks[0].text == saved + "\n\nReport for November 2026.\n"
    assert merge(out, incoming, incoming) == out
    assert any(c.code == "period" for c in preflight(out))


def test_receipt_will_not_exclude_matching_existing_edit():
    from app.monthly_report_period_items import apply_exclusions
    saved = "On 14 October 2026 the pump was serviced."
    current = draft(saved)
    out = merge(current, draft(saved + "\nNew confirmed wording."))
    assert out.blocks[0].text == saved + "\n\nNew confirmed wording."
    assert apply_exclusions(out.blocks[0], NOV).text == out.blocks[0].text


def test_changed_source_uses_projected_previous_for_replay_without_altering_raw_receipt():
    import pytest
    incoming = draft("Report for October 2026.\nOld note.")
    accepted = merge(None, incoming)
    revised = draft("Report for October 2026.\nNew note.")
    assert merge(accepted, revised, incoming).blocks[0].text == "Report for November 2026.\nNew note."
    edit = draft("Report for November 2026.\nOperator correction.")
    with pytest.raises(ValueError, match="differs"):
        merge(edit, revised, incoming)
    assert incoming.blocks[0].text == "Report for October 2026.\nOld note."


def test_narrative_dates_and_measured_totals_are_never_relabeled():
    originals = (
        "On 14 October 2026 the pump was serviced.",
        "The October 2026 utility total was 100 MWh.",
        "October 2026 results: 100 MWh.",
        "Status as of 10/2026",
        "10/2026",
        "October 2026",
        "On 34 October 2026 a unit was serviced.",
    )
    for wording in originals:
        assert roll_period_labels(wording, OCT, NOV) == wording
    out, _ = auto_roll_period_references(draft("\n".join(originals)), OCT)
    assert "14 November" not in out.blocks[0].text
    assert "100 MWh" not in out.blocks[0].text
    assert "34 October 2026" in out.blocks[0].text


def test_unknown_source_month_never_rolls_matching_previous_month():
    assert roll_period_labels("Report for October 2026.", None, NOV) == "Report for October 2026."


def test_bare_current_month_cover_does_not_relabel_prior_month():
    assert roll_period_labels("Report for October 2026.", NOV, NOV) == "Report for October 2026."


def test_cover_proven_nonadjacent_source_rolls_only_its_structural_label():
    SEP = ReportPeriod(2026, 9)
    text = "Report for September 2026.\nReport for October 2026.\nOn 20 September 2026, 10 units failed."
    assert roll_period_labels(text, SEP, NOV) == text.replace("Report for September", "Report for November", 1)


def test_starting_upload_saves_only_current_facts_and_retains_the_original(monkeypatch, tmp_path):
    from io import BytesIO
    from docx import Document
    from app import monthly_report_library as library
    from app.monthly_report_preview import section_preview_docx
    from tests.test_monthly_report_start_import import start_app, save_start

    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_heading(profile.facilities[0].title, 0)
    doc.add_paragraph("Monthly Report · July 2026")
    doc.add_heading("1 Organizational Chart", 1)
    table = doc.add_table(rows=2, cols=2)
    for row, values in zip(table.rows, (("Role", "Name"), ("Site lead", "Synthetic Contact"))):
        for cell, value in zip(row.cells, values):
            cell.text = value
    doc.add_heading("9 Priority Capital Renewal List", 1)
    for text in (
        "Report for July 2026.",
        "On 14 July 2026 the pump was serviced.",
        "The July 2026 utility total was 100 MWh.",
        "Retain the planning scope.",
    ):
        doc.add_paragraph(text)
    capital_rows = (("Facility", "Priority", "Recommendation"),
                    (profile.facilities[0].title, "2", "Synthetic standing pump register row"))
    table = doc.add_table(rows=2, cols=3)
    for row, values in zip(table.rows, capital_rows):
        for cell, value in zip(row.cells, values):
            cell.text = value
    path = tmp_path / "dated-source.docx"
    doc.save(path)
    original = path.read_bytes()
    app = start_app(monkeypatch, tmp_path, path)
    period_review = next((box for box in app.checkbox if box.label.startswith("This work belongs in")), None)
    if period_review is not None:
        period_review.check().run()
    button = next(b for b in app.button if b.label == "Continue to this month’s updates")
    assert not button.disabled, ([m.value for m in (*app.info, *app.warning, *app.error)],
                                 [b.label for b in app.checkbox])
    saved = save_start(app)
    capital = next(block for block in saved.blocks if block.key == "capital_renewal")
    assert not capital.text  # The standing table is not permission to import the old narrative.
    table, = capital.extra_tables
    assert (table.columns, *table.rows) == capital_rows
    preview = Document(BytesIO(section_preview_docx(saved, "capital")))
    rendered = "\n".join(p.text for p in preview.paragraphs)
    assert not any(text in rendered for text in ("Report for July 2026.", "Report for September 2026.",
        "Retain the planning scope.", "pump was serviced", "100 MWh"))
    assert any(tuple(tuple(cell.text for cell in row.cells) for row in grid.rows) == capital_rows
               for grid in preview.tables)
    retained = library.imported_original(profile.contract, profile.key)
    assert retained.read_bytes() == original
    retained_text = "\n".join(p.text for p in Document(retained).paragraphs)
    assert all(text in retained_text for text in ("Report for July 2026.", "Retain the planning scope.",
                                                   "pump was serviced", "100 MWh"))


def test_earlier_source_month_facts_are_excluded_across_new_year_and_undo_is_exact():
    from app.monthly_report_period_items import apply_exclusions, exclusions, restore_excluded

    source, target = ReportPeriod(2026, 12), ReportPeriod(2027, 1)
    facts = (
        "The pump was repaired in December.",
        "No leaks were found in December.",
        "The inspection was planned for December.",
        "A response was due in December.",
        "The bypass was active since December.",
        "Report for December 2026 was issued late.",
    )
    mixed = "Repaired in December 2026 and inspected in January 2027."
    original = draft("\n".join(("Reporting month: Dec", *facts, mixed)), period=target)
    updated = merge(None, original, source=source)
    block = updated.blocks[0]
    assert block.text.splitlines() == ["Reporting month: Jan 2027", mixed]
    assert {entry["text"] for entry in exclusions(block, target)} == set(facts)
    assert merge(updated, original, original, source=source) == updated
    restored = restore_excluded(block, target, facts[0], expected_fingerprint=block.fingerprint)
    assert restored.text.splitlines() == ["Reporting month: Jan 2027", mixed, facts[0]]
    assert apply_exclusions(restored, target) == restored
    resumed = replace(updated, blocks=(restored,))
    assert merge(resumed, original, original, source=source) == resumed
    assert any(c.code == "period" for c in preflight(updated))
    assert original.blocks[0].text.splitlines() == ["Reporting month: Dec", *facts, mixed]


def test_yearless_wording_needs_a_matching_source_month_and_date_context():
    for wording in ("Reporting period: October", "The inspection was due in October."):
        assert merge(None, draft(wording), source=None).blocks[0].text == wording
    relative = "The inspection is scheduled for next October."
    assert merge(None, draft(relative), source=OCT).blocks[0].text == relative
    # May and March are ordinary words outside month context; inside a
    # complete reporting-period heading their meaning is established.
    for month, name in ((3, "March"), (5, "May")):
        source = ReportPeriod(2026, month)
        text = f"Reporting period: {name}\nThe crew may march in formation.\nCompleted in {name}."
        updated = merge(None, draft(text), source=source)
        assert updated.blocks[0].text.splitlines() == ["Reporting period: November", "The crew may march in formation."]


def test_ambiguous_source_replay_preserves_edit_and_refuses_missing_prior_choice():
    import pytest
    from app.monthly_report_period_roll import read_cover_period, record_cover_period

    september = ReportPeriod(2026, 9)
    incoming = draft("Report for October 2026.\nIndependent standing wording.")
    source_sha = "a" * 64
    receipt = record_cover_period(incoming, source_sha, september)
    previous, selected = read_cover_period(receipt, source_sha)
    assert previous == incoming and selected == september
    with pytest.raises(ValueError, match="no longer matches"):
        read_cover_period(receipt, "b" * 64)

    first = merge(None, incoming, source=september)
    corrected = dict(source_period=OCT, verified=True, cover_choice_explicit=False,
                     cover_periods=(september, OCT))
    with pytest.raises(ValueError, match="was not recorded"):
        merge_period_checked_import(first, incoming, previous, **corrected)
    edited = replace(first, blocks=(replace(first.blocks[0], text="Operator kept this."),))
    with pytest.raises(ValueError, match="differs"):
        merge_period_checked_import(edited, incoming, previous, previous_source_period=selected, **corrected)
    assert edited.blocks[0].text == "Operator kept this."
    # Missing legacy month provenance does not block unrelated, identical text.
    unaffected = draft("Independent standing wording.")
    assert merge_period_checked_import(unaffected, unaffected, unaffected, **corrected) == unaffected


def test_mixed_quarter_deadlines_are_preserved_even_without_a_second_month_name():
    for deadline in ("Q1 2027", "Q4 2026", "next May"):
        line = f"Inspected October 2026; next check due {deadline}."
        assert merge(None, draft(line)).blocks[0].text == line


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
