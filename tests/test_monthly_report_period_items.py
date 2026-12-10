"""Specific old-period wording decisions never waive unrelated safety checks."""
from dataclasses import asdict, replace
from io import BytesIO

import pytest
from docx import Document
from streamlit.testing.v1 import AppTest

from app.monthly_report_checks import preflight
from app.monthly_report_docx import assemble_docx
from app.monthly_report_library import block_from_dict, save_snapshot, load_snapshot
from app.monthly_report_model import BlockSpec, ReportDraft, ReportPeriod, ReportSource, ResolvedBlock, SectionSpec, synthetic_profiles
from app.monthly_report_period_items import (
    HISTORICAL, apply_exclusions, historical_allowed, is_historical, item_sources,
    pending_items, resolve_item, restore_excluded,
)
from app.monthly_report_setup import merge_blocks
from app.monthly_report_sources import source_reference

OCTOBER = ReportPeriod(2026, 10)
OLD = "Inspected the synthetic pump on September 16, 2026."
SECOND = "Replaced a synthetic belt on September 20, 2026."
CURRENT = "October 2, 2026: current synthetic work."


def sample(text=OLD, key="activity_summary"):
    source = ReportSource("synthetic-source", "Synthetic vendor report.txt", "a" * 64, ".txt",
                          page_texts=(OLD, SECOND), selected_pages=(1, 2))
    block = ResolvedBlock(key, "This month", text=text, references=(source_reference(source, 1), source_reference(source, 2)))
    section = SectionSpec("activity", "2", "Activity", (BlockSpec(key, "rich_text"),))
    return ReportDraft(synthetic_profiles()[0], OCTOBER, "Synthetic reviewer", (section,), (block,), sources=(source,))


def resolve(draft, index=0, action="exclude"):
    block = draft.blocks[0]
    return replace(draft, blocks=(resolve_item(block, draft.period, index, action,
                    expected_fingerprint=block.fingerprint, sources=draft.sources),))


def test_one_item_is_labeled_in_actual_docx_and_other_dates_remain_reviewable():
    draft = sample(OLD + "\n" + SECOND + "\n" + CURRENT)
    from app.monthly_report_source_details import correct_source_details
    # A historical-period decision does not waive an unknown source site.
    assert any(c.code == "source_facility" and c.blocking for c in preflight(draft))
    corrected = correct_source_details(draft.sources[0], draft.profile, None, "north")
    draft = replace(draft, sources=(corrected,))
    first, second = pending_items(draft.blocks[0], OCTOBER, draft.sources)
    assert item_sources(draft.blocks[0], first, draft.sources) == ("Synthetic vendor report.txt · page/item 1",)
    assert item_sources(draft.blocks[0], second, draft.sources) == ("Synthetic vendor report.txt · page/item 2",)
    updated = resolve(draft)
    assert updated.sources == draft.sources
    assert updated.blocks[0].fingerprint != draft.blocks[0].fingerprint
    # Nothing is kept as history: the chosen earlier item leaves the report.
    assert updated.blocks[0].text == SECOND + "\n" + CURRENT
    assert HISTORICAL not in updated.blocks[0].text
    checks = [check for check in preflight(updated) if check.code == "period"]
    assert len(checks) == 1 and "September 20, 2026" in checks[0].message
    assert "September 16, 2026" not in checks[0].message
    document = Document(BytesIO(assemble_docx(updated, acknowledged_fingerprint=updated.fingerprint)))
    text = "\n".join(p.text for p in document.paragraphs)
    assert HISTORICAL not in text and OLD not in text
    assert SECOND in text and CURRENT in text
    assert draft.blocks[0].text.startswith(OLD)  # The input draft is unchanged.


@pytest.mark.parametrize("text", [
    "Completed synthetic work on November 1, 2026.",
    "Completed synthetic work on 2026-02-31.",
    "September 16, 2026: synthetic replacement cost $240.",
    "September 16, 2026 work. Completed another task November 1, 2026.",
    "September 16, 2026 work. Planned follow-up November 1, 2026.",
    "September 16, 2026 work and October 2, 2026 work.",
    "Completed synthetic work September 99, 2026.",
])
def test_future_invalid_or_priced_facts_are_never_dropped_automatically(text):
    draft = sample(text)
    assert not historical_allowed(text, OCTOBER)
    from app.monthly_report_period_roll import drop_earlier_dated_items
    # Wording that needs a person never leaves on its own.
    assert drop_earlier_dated_items(draft.blocks[0], OCTOBER, draft.sources) == draft.blocks[0]
    if "$" in text:
        assert any(c.code == "pricing" and c.blocking for c in preflight(draft))


def test_other_representations_and_hard_carried_gate_remain_independent():
    draft = resolve(sample())
    # An identical cell or caption is not the acknowledged narrative item.
    block = replace(draft.blocks[0], rows=((OLD,),), asset_captions=(OLD,))
    assert any(c.code == "period" for c in preflight(replace(draft, blocks=(block,))))
    ai_block = replace(block, ai_written=True)
    assert not pending_items(ai_block, OCTOBER, draft.sources)
    assert any(c.code == "period" for c in preflight(replace(draft, blocks=(ai_block,))))
    carried = sample(key="utility_analysis")
    carried = replace(carried, blocks=(replace(carried.blocks[0], references=(*carried.blocks[0].references, "report-period:2026-09")),))
    assert any(c.code == "carried_period" and c.blocking for c in preflight(carried))


def test_report_only_exclusion_survives_storage_merge_and_has_explicit_restore(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    original = sample(OLD + "\n" + CURRENT)
    snapshot = save_snapshot(original, expected_revision=0, entered_editor="Synthetic reviewer")
    updated = resolve(original, action="exclude")
    assert updated.sources == original.sources
    excluded = block_from_dict(asdict(updated.blocks[0]))
    assert excluded.text == CURRENT
    incoming = replace(original.blocks[0], text=OLD + "\nNew independent manual fact.")
    merged = merge_blocks(excluded, incoming)
    merged_draft = replace(updated, blocks=(merged,))
    assert any(c.code == "period_removed" and c.blocking for c in preflight(merged_draft))
    reconciled = apply_exclusions(merged, OCTOBER)
    assert OLD not in reconciled.text and CURRENT in reconciled.text and "New independent manual fact." in reconciled.text
    assert not any(c.code == "period_removed" for c in preflight(replace(updated, blocks=(reconciled,))))
    restored = restore_excluded(reconciled, OCTOBER, OLD, expected_fingerprint=reconciled.fingerprint)
    assert restored.text.count(OLD) == 1
    assert apply_exclusions(restored, OCTOBER) == restored
    assert any(c.code == "period" for c in preflight(replace(updated, blocks=(restored,))))
    # October-only suppression cannot silently omit November's imported item.
    assert OLD in apply_exclusions(merged, ReportPeriod(2026, 11)).text
    assert load_snapshot(original.profile.contract, original.profile.key, original.period) == snapshot


def test_duplicate_items_are_removed_one_at_a_time_and_pictures_keep_approval():
    from app.monthly_report_asset_review import approve_all_assets, pending_asset_indexes
    draft = sample(OLD + "\n" + OLD)
    block = replace(draft.blocks[0], asset_hashes=("synthetic-image",), asset_captions=("Synthetic caption",))
    block = approve_all_assets(block)
    draft = replace(draft, blocks=(block,))
    updated = resolve(draft, action="exclude")
    assert updated.blocks[0].text.count(OLD) == 1
    assert len(pending_items(updated.blocks[0], OCTOBER, updated.sources)) == 1
    assert pending_asset_indexes(updated.blocks[0]) == ()
    second = resolve(updated, action="exclude")
    assert not second.blocks[0].text.strip()
    merged = merge_blocks(second.blocks[0], draft.blocks[0])
    assert not apply_exclusions(merged, OCTOBER).text.strip()
    historical = resolve(replace(draft, blocks=(replace(block, text=OLD),)))
    assert pending_asset_indexes(historical.blocks[0]) == ()


APP = '''
import streamlit as st
from app.monthly_report_period_items_ui import render_period_items
from app.monthly_report_model import ReportPeriod
st.session_state["block"] = render_period_items(st.session_state["block"],ReportPeriod(2026,10),st.session_state["sources"],
    "fixture",section_title="Activity",editor_anchor="report-block-activity_summary")
'''


MIXED = "September 16, 2026 work and October 2, 2026 work."
MIXED_TWO = "September 18, 2026 work. Planned follow-up November 1, 2026."


def _run(block, sources):
    app = AppTest.from_string(APP)
    app.session_state["block"] = block
    app.session_state["sources"] = sources
    app.run()
    app.run()  # a first run may only clean earlier-dated lines; the card shows on the next
    assert not app.exception
    return app


def test_earlier_dated_items_leave_on_their_own_and_mixed_items_keep_one_action():
    draft = sample(OLD + "\n" + SECOND + "\n" + MIXED)
    app = _run(draft.blocks[0], draft.sources)
    block = app.session_state["block"]
    # Earlier-dated lines leave without a prompt or a history marker.
    assert OLD not in block.text and SECOND not in block.text and HISTORICAL not in block.text
    assert block.text.strip() == MIXED
    assert [button.label for button in app.button if button.label != "Restore this wording"] == ["Leave out"]
    assert not any("history" in caption.value.lower() for caption in app.caption)
    next(button for button in app.button if button.label == "Leave out").click().run()
    app.run()
    assert MIXED not in app.session_state["block"].text


def test_period_card_copy_explains_the_one_report_only_action_once():
    block = replace(sample(MIXED + "\n" + MIXED_TWO).blocks[0], references=())
    app = _run(block, ())
    assert app.session_state["block"] == block
    captions = [caption.value for caption in app.caption]
    assert captions.count("Leave out removes it from this report only; originals stay unchanged.") == 1
    assert captions.count("No exact source passage linked.") == 2
    assert sum(markdown.value == "[Edit text](#report-block-activity_summary)"
               for markdown in app.markdown) == 2
    assert [button.label for button in app.button] == ["Leave out"] * 2


@pytest.mark.parametrize("text", [
    "September 16, 2026 work and October 2, 2026 work.",
    "September 16, 2026 work. Planned follow-up November 1, 2026.",
    "Completed synthetic work September 99, 2026.",
    "September 16, 2026: synthetic replacement cost $240.",
])
def test_unsafe_wording_stays_with_one_leave_out_action_and_no_history_choice(text):
    draft = sample(text)
    app = _run(draft.blocks[0], draft.sources)
    assert not any(button.label == "Keep as history" for button in app.button)
    assert not next(button for button in app.button if button.label == "Leave out").disabled
    assert app.session_state["block"] == draft.blocks[0]


def test_retired_historical_action_is_rejected():
    """#1358/#1427: earlier-dated wording is excluded or restored, never
    relabeled historical; resolve_item rejects the retired action."""
    draft = sample()
    with pytest.raises(ValueError, match="Choose a supported item operation"):
        resolve(draft, action="historical")
    # The rejection leaves the wording untouched and still reviewable.
    assert draft.blocks[0].text == OLD
    assert pending_items(draft.blocks[0], OCTOBER, draft.sources)
