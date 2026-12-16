"""Synthetic picker evidence is bounded and drops all unrecognized payloads."""
import json

import pytest

pytest.importorskip("playwright.sync_api")
from scripts.qa_monthly_picker_delivery import PickerDelivery
from streamlit.proto.BackMsg_pb2 import BackMsg
from streamlit.proto.ForwardMsg_pb2 import ForwardMsg


def test_delivery_records_known_ids_but_not_values_or_unrelated_frames():
    trace = PickerDelivery()
    trace.boundary("request", "Monthly Activity Summary")
    trace.browser_message("SYNTHETIC_MONTHLY_PICKER pointer_option review_report")
    trace.browser_message("SYNTHETIC_MONTHLY_PICKER pointer_option report_review")
    trace.browser_message("SYNTHETIC_MONTHLY_PICKER click_option activity")
    trace.browser_message("SYNTHETIC_MONTHLY_PICKER click_option SYNTHETIC-PRIVATE-VALUE")
    trace.sent(b"\xff")
    back = BackMsg()
    back.rerun_script.widget_states.widgets.add(id="report_text_field", string_value="SYNTHETIC-PRIVATE-TEXT")
    back.rerun_script.widget_states.widgets.add(id="scope_editor_page_select_top", string_value="3 of 13 · Monthly Activity Summary")
    back.rerun_script.widget_states.widgets.add(id="scope_editor_page_select_top", string_value="SYNTHETIC-PRIVATE-CHOICE")
    trace.sent(back.SerializeToString())
    forward = ForwardMsg()
    forward.delta.new_element.html.body = '<span hidden data-epc-monthly-surface="activity"></span>'
    trace.received(forward.SerializeToString())
    forward.delta.new_element.html.body = '<span hidden data-epc-monthly-surface="synthetic_confidential"></span>'
    trace.received(forward.SerializeToString())
    trace.boundary("boundary_end", "Monthly Activity Summary")

    class SyntheticPage:
        def evaluate(self, _):
            return "SYNTHETIC-PRIVATE-SURFACE"

    evidence = trace.failure_evidence(SyntheticPage())
    assert evidence["rendered_surface_at_failure"] == "unavailable"
    assert [(row["stage"], row["section"]) for row in evidence["events"]] == [
        ("request", "activity"), ("pointer_option", "report_review"), ("click_option", "activity"),
        ("outgoing_section", "activity"), ("outgoing_section", "other"),
        ("server_surface", "activity"), ("server_surface", "other"), ("boundary_end", "activity"),
    ]
    assert "SYNTHETIC-PRIVATE" not in json.dumps(evidence)
    assert all(set(row) == {"attempt", "stage", "section"} for row in evidence["events"])
    for _ in range(400):
        trace.browser_message("SYNTHETIC_MONTHLY_PICKER pointer_option outside")
    assert len(trace.events) == 160
