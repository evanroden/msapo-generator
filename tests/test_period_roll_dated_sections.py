from dataclasses import replace

from app.monthly_report_model import ReportPeriod, ResolvedBlock
from app.monthly_report_period_roll import (
    auto_roll_period_references, cleared_text, names_prior_month)
from test_monthly_report_period_roll import draft


def test_prior_month_prose_in_dated_section_is_dropped_not_renamed():
    d = draft("Boiler #6 October work finished.\nNew chiller commissioned 11/05/2026.", key="activity_summary")
    out, _ = auto_roll_period_references(d)
    assert out.blocks[0].text.strip() == "New chiller commissioned 11/05/2026."
    assert "November work" not in out.blocks[0].text


def test_standing_sections_still_carry():
    d = draft("Escalation contact: on call.\nPending since October.", key="proposals_notes")
    out, _ = auto_roll_period_references(d)
    assert "on call" in out.blocks[0].text


def test_ai_dated_block_is_cleared_whole_with_undo_text():
    block = replace(draft("October service calls were completed.", key="activity_summary").blocks[0], ai_written=True)
    out, _ = auto_roll_period_references(replace(draft(""), blocks=(block,)))
    new = out.blocks[0]
    assert new.text == "" and not new.ai_written
    assert cleared_text(new, ReportPeriod(2026, 11)) == "October service calls were completed."


def test_ai_dated_block_without_prior_month_is_kept():
    block = replace(draft("Chiller ran normally.", key="activity_summary").blocks[0], ai_written=True)
    out, _ = auto_roll_period_references(replace(draft(""), blocks=(block,)))
    assert out.blocks[0].text == "Chiller ran normally."


def test_service_call_rows_from_prior_month_are_dropped():
    block = ResolvedBlock("service_calls", "This month", rows=(
        ("1", "10/15/2026", "Boiler", "Repair", "B6"), ("2", "11/03/2026", "Chiller", "Check", "C1")))
    out, _ = auto_roll_period_references(replace(draft(""), blocks=(block,)))
    assert [r[0] for r in out.blocks[0].rows] == ["2"]


def test_january_roll_names_december_as_prior():
    assert names_prior_month("December readings", ReportPeriod(2027, 1))
    assert not names_prior_month("November readings", ReportPeriod(2027, 1))


def test_emptied_dated_section_shows_new_month_placeholder():
    from app.monthly_report_period_roll import roll_placeholder
    out, _ = auto_roll_period_references(draft("Boiler October work.", key="activity_summary"))
    assert roll_placeholder(out.blocks[0], ReportPeriod(2026, 11)) == "No November entry yet."
    filled = replace(out.blocks[0], text="New work.")
    assert roll_placeholder(filled, ReportPeriod(2026, 11)) == ""
    assert roll_placeholder(draft("").blocks[0], ReportPeriod(2026, 11)) == ""


def test_progress_photos_leave_at_roll_dated_or_not():
    # Improvements is a one-month-activity section: its photos are this month's
    # progress and clear at the roll whether the caption is dated or not.
    block = ResolvedBlock("improvements", "This month", asset_hashes=("a" * 64, "b" * 64, "c" * 64, "d" * 64),
                          asset_captions=("October pump repair", "Oct 15 boiler", "Chiller 11/04/2026", "Roof drain"))
    out, _ = auto_roll_period_references(replace(draft(""), blocks=(block,)))
    new = out.blocks[0]
    assert new.asset_captions == () and new.asset_hashes == ()


def test_cleared_ai_block_can_be_brought_back_once():
    from app.monthly_report_period_roll import restore_cleared, roll_placeholder
    block = replace(draft("October service calls were completed.", key="activity_summary").blocks[0], ai_written=True)
    out, _ = auto_roll_period_references(replace(draft(""), blocks=(block,)))
    cleared = out.blocks[0]
    back = restore_cleared(cleared, ReportPeriod(2026, 11))
    assert back.text == "October service calls were completed." and not back.ai_written
    assert restore_cleared(back, ReportPeriod(2026, 11)) is None
    assert roll_placeholder(back, ReportPeriod(2026, 11)) == ""
    assert restore_cleared(draft("").blocks[0], ReportPeriod(2026, 11)) is None
