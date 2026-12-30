"""A new month's Proposals start as "None", and one press brings back the earlier ones (#1639).

Through the real page: September is saved with a proposal and its picture,
then October is opened, saved, reopened and carried over. Synthetic data only.
"""
from dataclasses import replace

import pytest

from app import monthly_report_library as library
from app.monthly_report_asset_review import approve_asset, pending_asset_indexes
from app.monthly_report_followups import previous_pictures_key, proposal_carryover_available
from app.monthly_report_model import ReportDraft, ReportFollowUp
from app.monthly_report_start_replay import merge_starting_drafts
from tests.test_monthly_organization_artwork_journey import (  # noqa: F401
    ACTOR, CONTRACT, DAY, NORTH, OCTOBER, SEPTEMBER, opened, press, reference_report, session_entry, upload,
)
from tests.test_proposals_none_carryover_1639 import OLDER, PICTURES, _block, _with_block

WAITING = previous_pictures_key("proposals")
CARRY_OVER = "Carry over proposals from the previous report"


def shown(app):
    """(the page says None, the page offers last month's proposals)"""
    return "None" in [item.value for item in app.markdown], CARRY_OVER in [button.label for button in app.button]


def proposals(draft):
    """(this month's pictures, the ones that wait, what is included of the follow-ups)"""
    current, waiting = _block(draft, "proposals"), _block(draft, WAITING)
    return (current.asset_hashes if current and current.source != "Omit" else (),
            waiting.asset_hashes if waiting else (), [item.text for item in draft.follow_ups if item.included])


@pytest.fixture
def october(opened, monkeypatch, tmp_path):  # noqa: F811
    """October's report of a site whose saved September report has a proposal with a picture."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    report = _with_block(opened(NORTH, SEPTEMBER), "proposals", source="This month",
                         asset_hashes=(OLDER,), asset_captions=("Synthetic drawing",))
    report = replace(
        report, blocks=tuple(approve_asset(block, 0) if block.key == "proposals" else block for block in report.blocks),
        follow_ups=(ReportFollowUp("valve", "proposal", "Synthetic valve proposal", "2026-09", status="pending"),))
    library.save_snapshot(report, expected_revision=0, assets=tuple(PICTURES.items()))
    return opened(NORTH, OCTOBER)


def test_one_press_brings_back_last_months_proposals(october, opened):  # noqa: F811
    def save(revision):
        next(field for field in opened.app.text_input if field.label == "Prepared by").set_value(ACTOR).run()
        press(opened.app, "Save shared version")
        snapshot = library.load_snapshot(CONTRACT, october.profile.key, OCTOBER)
        assert snapshot.revision == revision
        return snapshot.draft

    offered = ((), (OLDER,), [])
    assert proposals(october) == offered and shown(opened.app) == (True, True)
    # Saving and opening again, also elsewhere, neither takes nor loses the offer.
    assert proposals(save(1)) == offered
    assert proposals(opened(NORTH, OCTOBER)) == offered and shown(opened.app) == (True, True)

    press(opened.app, CARRY_OVER)
    carried = ((OLDER,), (), ["Synthetic valve proposal"])
    draft = session_entry(opened.app, "_draft", ReportDraft)[1]
    assert proposals(draft) == carried and shown(opened.app) == (False, False)
    block = _block(draft, "proposals")
    assert block.asset_captions == ("Synthetic drawing",) and not pending_asset_indexes(block)
    assert proposals(save(2)) == carried
    assert proposals(opened(NORTH, OCTOBER)) == carried and shown(opened.app) == (False, False)


def test_an_import_into_the_open_report_keeps_the_offer(october, tmp_path):
    incoming = upload(reference_report(tmp_path / "north.docx", NORTH, "October 2026", (DAY,)), NORTH, OCTOBER).draft
    merged = merge_starting_drafts(october, replace(incoming, profile=october.profile))
    assert _block(merged, DAY).asset_hashes and proposals(merged) == proposals(october)
    assert proposal_carryover_available(merged)
