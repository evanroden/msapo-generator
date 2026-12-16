"""Issue #303: status surfaces must match the generation gate in the same
interaction, and QA-staged synthetic files must be reachable for review in
the current report."""
from dataclasses import replace
from pathlib import Path

import pytest

from app.monthly_report_sources import ingest
from test_monthly_report_sources import pdf_bytes
from test_monthly_report_ui import monthly
from test_monthly_report_upload_ui import current_draft


def _spine_states(app):
    spine = next(m.value for m in app.markdown if '<nav class="po-step-spine"' in m.value)
    states = {}
    for number in (1, 2, 3, 4):
        marker = f"Step {number}:"
        start = spine.index(marker)
        label = spine[start:start + 80]
        states[number] = ("Complete" if ". Complete." in label else
                          "Current" if ". Current." in label else "Not yet ready")
    return states


def _coverage_caption(app):
    return next(c.value for c in app.caption if c.value.startswith("All sources ·"))


def test_resolving_last_source_item_updates_step_nav_and_counts_same_render(monkeypatch, tmp_path):
    from app import web_ui
    monkeypatch.setattr(web_ui, "device_token", lambda cookies: "b" * 32)
    app = monthly(monkeypatch, tmp_path)
    next(w for w in app.text_input if w.label == "Prepared by").set_value("Synthetic Editor").run()
    draft = current_draft(app)
    content, _ = ingest(draft.profile, "synthetic-novice.pdf", pdf_bytes(1))
    content = replace(content, source=replace(
        content.source, facility=draft.profile.facilities[0].title,
        service_date="2026-09-03", classification="Vendor service"))
    draft = replace(draft, sources=(content.source,))
    prefix = next(k[:-6] for k, v in app.session_state.filtered_state.items()
                  if k.startswith("report_guided_") and k.endswith("_draft") and hasattr(v, "blocks"))
    app.session_state[prefix + "_draft"] = draft
    app.session_state[prefix + "_evidence"] = (content,)
    app.session_state[prefix + "_batch_files_open"] = True
    app.run()
    assert not app.exception
    assert _spine_states(app)[2] == "Current"
    assert "1 issues need review" in _coverage_caption(app)

    # Resolve the last required source item: exclude the only page.
    next(b for b in app.button if b.key.startswith(prefix + "_evidence_" + content.source.id + "_omit_page")).click().run()
    assert not app.exception
    resolved = current_draft(app)
    assert dict(resolved.sources[0].client_page_exclusions), "page decision must be recorded"

    # The gate no longer blocks on this source, so the step navigation must
    # not keep calling Sources current or later steps not ready.
    states = _spine_states(app)
    assert states[2] == "Complete", states
    assert states[3] in {"Complete", "Current"}, states
    assert states[4] in {"Current", "Complete"}, states

    # The sources summary must describe the resolved draft, not the
    # pre-correction snapshot.
    from app.monthly_report_extraction_coverage import all_sources_summary, source_coverage
    contents = {c.source.id: c for c in app.session_state[prefix + "_evidence"]}
    expected = all_sources_summary(tuple(
        source_coverage(resolved, source, contents.get(source.id))
        for source in resolved.sources))
    caption = _coverage_caption(app)
    file_word = 'file' if expected['files'] == 1 else 'files'
    assert f"{expected['files']} {file_word} tracked" in caption, caption
    assert f"{expected['issues']} issues need review" in caption, caption


QA_SOURCE = """from pathlib import Path
import streamlit as st
from app.monthly_report_testing import isolated
from app.monthly_report_testing_ui import render
from app.monthly_report_ui import _field, _move
with isolated("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"):
    render("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "", _field, _move, Path(st.session_state["_qa_base"]))
"""


def test_staged_synthetic_files_are_reachable_in_current_report(monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app import monthly_report_section_preview_ui as section_ui
    monkeypatch.setattr(section_ui, "render_section_preview", lambda *a, **kw: None)
    app = AppTest.from_string(QA_SOURCE, default_timeout=30)
    app.session_state["_qa_base"] = str(tmp_path)
    app.run()
    assert not app.exception
    next(b for b in app.button if b.label == "Load known-value report").click().run()
    assert not app.exception
    # Move to a different month than the fixture's September so the current
    # report no longer shares the fixture editor identity.
    next(w for w in app.selectbox if w.label == "Reporting month").set_value((2026, 10)).run()
    assert not app.exception
    next(b for b in app.button if b.label == "Load checked-in synthetic documents").click().run()
    assert not app.exception

    next(b for b in app.button if b.label == "Stage sample files for review in this test").click().run()
    assert not app.exception
    staged = [c.value for c in app.caption if c.value.startswith("Staged ")]
    assert staged, [c.value for c in app.caption]
    assert "Add work-order spreadsheets" not in staged[0], staged[0]

    # The staged files must be listed for review in this (October) report:
    # the coverage summary counts them and the source manager offers them.
    caption = _coverage_caption(app)
    assert "0 files tracked" not in caption, caption
    review_options = []
    for box in app.selectbox:
        if box.label == "File to review":
            review_options.extend(str(option) for option in box.options)
    assert any("QA_" in option for option in review_options), review_options
