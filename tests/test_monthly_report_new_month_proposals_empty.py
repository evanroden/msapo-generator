"""A new month's Pending & Declined Proposals start empty (#1259)."""
from dataclasses import replace

from app.monthly_report_followups import seed_followups
from app.monthly_report_model import (
    ReportDraft, ReportPeriod, ReportTable, ResolvedBlock, default_sections, synthetic_profiles,
)
from app.monthly_report_setup import new_month_draft


def draft_with_proposal():
    section = next(s for s in default_sections() if s.key == "proposals")
    block = ResolvedBlock("proposals", "This month", asset_hashes=("a" * 64,), asset_captions=("cap",),
                          extra_tables=(ReportTable(("Proposal ID", "Scope", "Status"),
                                                    (("001", "Replace actuator", "Pending"),)),))
    draft = ReportDraft(synthetic_profiles()[0], ReportPeriod(2026, 9), "Synthetic Reviewer", (section,), (block,))
    return replace(draft, follow_ups=seed_followups(draft))


def test_new_month_starts_with_no_proposals_even_when_edited():
    draft = draft_with_proposal()
    edited = replace(draft, follow_ups=tuple(replace(f, text=f.text + "; edited") for f in draft.follow_ups))
    for source in (draft, edited):
        month = new_month_draft(source, ReportPeriod(2026, 10), fresh_proposals=True)
        assert not [f for f in month.follow_ups if f.category == "proposal" and f.included]
        block = month.blocks[0]
        assert block.asset_hashes == () and block.asset_captions == ()
        assert all(not t.rows for t in block.extra_tables)


def test_left_out_proposal_stays_a_tombstone():
    draft = draft_with_proposal()
    draft = replace(draft, follow_ups=tuple(replace(f, included=False) for f in draft.follow_ups))
    month = new_month_draft(draft, ReportPeriod(2026, 10), fresh_proposals=True)
    assert [f.included for f in month.follow_ups if f.category == "proposal"] == [False]


def test_default_rollover_is_unchanged():
    month = new_month_draft(draft_with_proposal(), ReportPeriod(2026, 10))
    assert any(f.category == "proposal" for f in month.follow_ups)
