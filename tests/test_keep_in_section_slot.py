"""A picture kept in its section must not inherit a section-title slot (#1275).

Synthetic only. "Keep in this section" stores no destination; the fallback
used the picture's suggested slot, so a second picture suggested for the
section title landed on the same single-picture slot as the one the reviewer
chose for it, and the import merge rejected the whole report.
"""

from types import SimpleNamespace

from app.monthly_report_sections import _undecided_slot


def item(slot):
    return SimpleNamespace(section="scorecards", suggested_slot=slot)


def test_kept_picture_does_not_take_the_section_title_slot():
    plan = {"target": "scorecards"}
    slot = _undecided_slot(plan, item("divider_scorecards"), {"divider_scorecards", "utility_analysis"})
    assert not slot.startswith("divider_")


def test_kept_picture_keeps_a_non_title_suggestion():
    plan = {"target": "scorecards"}
    assert _undecided_slot(plan, item("utility_analysis"), {"divider_scorecards", "utility_analysis"}) == "utility_analysis"
