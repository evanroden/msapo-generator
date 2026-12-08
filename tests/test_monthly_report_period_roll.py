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


def test_import_rolls_labels_keeps_earlier_events_silently_and_never_prefixes():
    d = draft("Summary for October 2026.\nChiller serviced September 16, 2026.\nBelt replaced October 14, 2026.")
    assert any(c.code == "period" for c in preflight(d))
    out, summary = auto_roll_period_references(d)
    assert out.blocks[0].text.splitlines() == ["Summary for November 2026.", "Chiller serviced September 16, 2026.",
                                               "Belt replaced October 14, 2026."]
    assert "Historical context" not in out.blocks[0].text
    assert not any(c.code == "period" for c in preflight(out))
    assert summary.rolled_blocks == 1 and summary.kept_blocks == 1 and "Updated" in summary.note


def test_editing_a_kept_line_brings_the_check_back():
    out, _ = auto_roll_period_references(draft("Chiller serviced September 16, 2026."))
    edited = replace(out.blocks[0], text="Chiller serviced September 17, 2026.")
    assert any(c.code == "period" for c in preflight(replace(out, blocks=(edited,))))


def test_future_dates_prices_and_invalid_dates_still_need_review():
    d = draft("Reschedule for December 5, 2026.\nOctober 3, 2026 quote $4,200.\nSeen 9/31/2026.")
    out, summary = auto_roll_period_references(d)
    assert out.blocks[0].text == d.blocks[0].text and not summary.note
    assert any(c.code == "period" for c in preflight(out))


def test_ai_text_identity_and_omitted_blocks_are_not_edited():
    ai = replace(draft("October 2026 summary").blocks[0], ai_written=True)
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
    d = draft("Summary for October 2026.")
    other = ResolvedBlock("other_notes", "This month", text="October 2026 note by hand")
    d = replace(d, blocks=(*d.blocks, other))
    out = auto_roll_imported_blocks(d, {"activity_summary"})
    assert out.blocks[0].text == "Summary for November 2026."
    assert out.blocks[1].text == "October 2026 note by hand"
