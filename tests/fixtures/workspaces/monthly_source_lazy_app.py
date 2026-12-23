"""Isolated native-browser A30 fixture. Synthetic sources only.

Uses the real guided source manager and native Streamlit forms, not injected
widget state. Never opens a client profile, reads remotely or writes production.
"""
from dataclasses import replace
from html import escape
import json
from pathlib import Path
import sys

# Streamlit puts this directory first on sys.path, where app.py is another
# fixture. Import the repository's app package, as the other fixtures do.
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import pymupdf as fitz
import streamlit as st

from app.monthly_report_model import ReportDraft, ReportPeriod, SectionSpec, synthetic_profiles
from app.monthly_report_source_manager_ui import render_guided_source_manager
from app.monthly_report_sources import ingest, _path

st.set_page_config(page_title="Synthetic A30 source mount", layout="wide")


def field(key, value):
    st.session_state.setdefault(key, value)
    return key


if "a30_fixture_report" not in st.session_state:
    profile = synthetic_profiles()[0]
    contents = []
    for index in range(50):
        with fitz.open() as pdf:
            page = pdf.new_page()
            page.insert_text((40, 80), "TEST ONLY: SYNTHETIC A30 FILE")
            page.insert_text((40, 120), "Demonstration North Facility")
            page.insert_text((40, 160), f"Synthetic one-page inspection {index:02d}")
            original = pdf.tobytes()
        content, _ = ingest(profile, f"synthetic-source-{index:02d}.pdf", original)
        contents.append(content)
    st.session_state["a30_fixture_report"] = ReportDraft(
        profile, ReportPeriod(2026, 9), "Synthetic editor",
        (SectionSpec("scorecards", "3", "Scorecards", ()),), (),
        sources=tuple(c.source for c in contents))
    st.session_state["a30_evidence"] = tuple(contents)

# Neutral fixture-only rerun exposes the old-source delivery/active-source
# handoff without reading, submitting or changing any report data.
st.button("Refresh synthetic source view", key="a30_fixture_refresh")
# Exercise changing statuses on two nonselected synthetic files. Originals are
# retained in the disposable fixture session and restored byte-for-byte.
if st.button("Toggle synthetic other-file availability", key="a30_fixture_toggle"):
    sources = (item.source for item in st.session_state["a30_evidence"][-2:])
    paths = tuple(_path(st.session_state["a30_fixture_report"].profile, source.sha256, source.suffix)
                  for source in sources)
    retained = st.session_state.pop("a30_fixture_retained_original", None)
    if retained is None:
        st.session_state["a30_fixture_retained_original"] = tuple(path.read_bytes() for path in paths)
        for path in paths:
            path.unlink()
    else:
        for path, original in zip(paths, retained):
            path.write_bytes(original)
if st.button("Rotate synthetic editor incarnation", key="a30_fixture_rotate"):
    st.session_state["a30_widget_incarnation"] = str(int(st.session_state.get("a30_widget_incarnation", "0")) + 1)
if st.button("Toggle synthetic source warning", key="a30_fixture_warning"):
    st.session_state["a30_fixture_warning_on"] = not st.session_state.get("a30_fixture_warning_on", False)
st.session_state["_monthly_source_detail_forms"] = {}
st.session_state["_monthly_source_details_managed"] = True
st.session_state["a30_diagnostic_render_seq"] = st.session_state.get("a30_diagnostic_render_seq", 0) + 1
draft = st.session_state["a30_fixture_report"]
# Change only this synthetic display warning, so a test can exercise the real
# native expander when compact_problems changes without fabricating evidence.
from app import monthly_report_source_details as source_details
_original_detail_problems = source_details.detail_problems
def _synthetic_detail_problems(source, profile, period, **kwargs):
    result = _original_detail_problems(source, profile, period, **kwargs)
    if st.session_state.get("a30_fixture_warning_on") and source.filename == "synthetic-source-00.pdf":
        return (*result, "synthetic warning for label test")
    return result
source_details.detail_problems = _synthetic_detail_problems
try:
    draft, blocks = render_guided_source_manager(
        draft, {block.key: block for block in draft.blocks}, "a30", field,
        lambda report, blocks, additions, specs, prefix: (report, blocks),
        lambda prefix, sources: sources,
    )
finally:
    source_details.detail_problems = _original_detail_problems
draft = replace(draft, blocks=tuple(blocks.values()))
st.session_state["a30_fixture_report"] = draft
# Like the guided page, apply a manager close or source switch with the one
# post-commit refresh rerun (monthly_report_guided._refresh_period_editors_after_commit).
if st.session_state.pop("a30_period_editor_refresh", False):
    st.rerun()

# Browser-only observation; the UI never reads/writes this marker.
receipt = {
    "render_seq": st.session_state["a30_diagnostic_render_seq"],
    "warning_on": st.session_state.get("a30_fixture_warning_on", False),
    "first_expander_default": st.session_state.get("a30_source_expander_defaults", {}).get("defaults", {}).get(draft.sources[0].id),
    "sources": len(draft.sources),
    "dates": {source.filename: source.service_date for source in draft.sources},
    "residents": len(st.session_state.get("a30_source_resident_forms", ())),
    "opened": bool(st.session_state.get("a30_batch_files_open", False)),
    "routes": len(st.session_state.get("a30_evidence_destination_route_values", {})),
    "other_missing": "a30_fixture_retained_original" in st.session_state,
}
st.markdown('<span data-a30-receipt="' + escape(json.dumps(receipt, sort_keys=True), quote=True) +
            '" hidden></span>', unsafe_allow_html=True)
