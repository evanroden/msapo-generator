"""Independently recover each picture role while retaining the other three."""

from dataclasses import replace
from io import BytesIO

from docx import Document
from docx.oxml.ns import qn
import pytest

from app import monthly_report_library as library
from app.monthly_report_asset_review import approve_asset, pending_asset_indexes
from scripts.qa_four_slot_recovery_fixture import LABELS, SLOTS
from tests.test_monthly_report_four_slot_recovery import (
    CONTINUE, button, combined,
)
from tests.test_monthly_report_four_slot_shared_output_b04 import _pixels
from tests.test_monthly_report_start_import import save_start
from tests.test_monthly_report_starting_replay_edits import repeat_saved_start


def _source_pixels(path):
    document = Document(BytesIO(path.read_bytes()))
    return tuple(
        _pixels(document.part.related_parts[blip.get(qn("r:embed"))].blob)
        for blip in document.element.body.xpath(".//a:blip")
    )


@pytest.mark.parametrize("selected", range(len(SLOTS)), ids=SLOTS)
def test_single_incoming_role_keeps_other_three_and_reopens_shared_snapshot(
        combined, selected):
    app, initial, manual, first, second = combined
    originals = first.read_bytes(), second.read_bytes()
    old_pixels, new_pixels = _source_pixels(first), _source_pixels(second)
    assert len(old_pixels) == len(new_pixels) == 4
    assert not set(old_pixels) & set(new_pixels)
    contract, site, period = initial.profile.contract, initial.profile.key, initial.period
    before = library.load_snapshot(contract, site, period)
    assert before.draft == initial and before.revision == 1

    # The combined fixture has already routed all four incoming pictures
    # and moved to conflict review, where the routing radios are no longer
    # present. Reopen the same original in a fresh Starting review before
    # routing. Submit all four choices together so a partially changed plan
    # cannot move us to the next step before the other omissions are entered.
    app = repeat_saved_start()
    assert not app.exception
    radios = [r for r in app.radio if r.label == "Use this picture"]
    assert len(radios) == len(SLOTS)
    slot, label = SLOTS[selected], LABELS[selected]
    for index, radio in enumerate(radios):
        radio.set_value(slot if index == selected else "")
    app.run()
    assert not app.exception
    assert {b.label for b in app.button if b.label.startswith("Use incoming ")} == {
        "Use incoming " + label,
    }
    assert button(app, CONTINUE).disabled
    button(app, "Keep current " + label + " and return to review").click().run()
    assert not app.exception and button(app, CONTINUE).disabled
    assert library.load_snapshot(contract, site, period) == before
    retry = [b for b in app.button if b.label == "Retry report page comparison"]
    if retry:
        retry[0].click().run()
    button(app, "Use incoming " + label).click().run()
    assert not app.exception and not button(app, CONTINUE).disabled
    assert library.load_snapshot(contract, site, period) == before
    delivered = save_start(app)

    def picture(block):
        assert len(block.asset_hashes) == 1
        return _pixels(library.read_asset(contract, site, block.asset_hashes[0]))

    for index, key in enumerate(SLOTS):
        old = next(b for b in initial.blocks if b.key == key)
        current = next(b for b in delivered.blocks if b.key == key)
        if index == selected:
            assert picture(current) == new_pixels[index]
            assert current.references != old.references
            assert pending_asset_indexes(current) == (0,)
        else:
            assert current.asset_hashes == old.asset_hashes
            assert current.references == old.references
            assert picture(current) == old_pixels[index]
            assert pending_asset_indexes(current) == pending_asset_indexes(old)
    assert next(b.text for b in delivered.blocks if b.key == "activity_summary") == manual
    contact = next(b for b in delivered.blocks if b.key == "contact_matrix")
    # This picture-owned single-site contact block must not manufacture rows.
    assert not contact.rows and not contact.extra_tables

    reviewed = replace(delivered, blocks=tuple(
        approve_asset(b, 0) if b.key == slot else b for b in delivered.blocks))
    saved = library.save_snapshot(reviewed, expected_revision=before.revision,
                                  entered_editor="Synthetic Reviewer")
    reopened = library.load_snapshot(contract, site, period)
    assert reopened == saved and reopened.revision == 2
    assert library.load_snapshot_version(contract, site, period, 1) == before
    assert not pending_asset_indexes(next(b for b in reopened.draft.blocks if b.key == slot))
    for index, key in enumerate(SLOTS):
        current = next(b for b in reopened.draft.blocks if b.key == key)
        assert picture(current) == (new_pixels[index] if index == selected else old_pixels[index])
    assert next(b.text for b in reopened.draft.blocks if b.key == "activity_summary") == manual
    assert (first.read_bytes(), second.read_bytes()) == originals
