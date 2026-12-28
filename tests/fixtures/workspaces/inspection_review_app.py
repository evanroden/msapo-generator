"""Disposable synthetic host for the real source-manager inspection workflow."""
from dataclasses import asdict, replace
from html import escape
import json
import os
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
import streamlit as st
from scripts.workspace_browser_observations import require_synthetic_root

base = Path(os.environ.get("EPC_DATA_DIR", "")).resolve()
require_synthetic_root(base)
if os.environ.get("EPC_INSPECTION_REVIEW_FIXTURE") != "1" or st.query_params:
    raise ValueError("This fixture requires isolated synthetic storage and no query parameters.")
token = st.context.cookies.get("epc_device_id", "")
if not re.fullmatch(r"[0-9a-f]{32}", token):
    raise ValueError("Use a fresh isolated browser identity.")
if not getattr(sys, "_inspection_review_network_guard", False):
    def guard(event, args):
        if event in {"socket.connect", "socket.getaddrinfo"}:
            address = args[1] if event == "socket.connect" else args[0]
            host = address[0] if isinstance(address, tuple) else address
            if host not in {"127.0.0.1", "localhost", "::1", None}:
                raise AssertionError("Synthetic inspection review blocked external network")
    sys.addaudithook(guard)
    sys._inspection_review_network_guard = True

from app import monthly_report_inspection_review as review, monthly_report_library as library, monthly_report_sources as sources
from app.monthly_report_model import ReportDraft, ReportPeriod, ResolvedBlock, default_sections, synthetic_profiles
from app.monthly_report_source_manager_ui import render_guided_source_manager
from app.monthly_report_source_recovery import restore_sources
from app.monthly_report_guided import _apply_prepared, _keep_missing_sources, _refresh_period_editors_after_commit
from app.monthly_report_ui import _field

st.set_page_config(page_title="Synthetic inspection review QA", layout="wide")
if library._root().resolve() != (base / "monthly_reports").resolve():
    raise ValueError("The fixture cannot access a non-disposable report library.")
st.warning("ISOLATED SYNTHETIC TEST — invented source rows only.")
prefix = "inspection_browser"
profile = replace(synthetic_profiles()[0], key="inspection-" + token)
period = ReportPeriod(2026, 9)
loaded = library.load_snapshot(profile.contract, profile.key, period)
# Only one synthetic browser case sets this cookie. Its report prints both
# sections that can hold readings, so the reviewer has a choice to make.
two_sections = st.context.cookies.get("inspection_two_sections") == "1"
if "draft" not in st.session_state:
    st.session_state.draft = loaded.draft if loaded else ReportDraft(
        profile, period, "Synthetic Editor", tuple(s for s in default_sections() if s.key == "activity" or two_sections and s.key == "issues"),
        (ResolvedBlock("activity_summary", "This month", text="Keep this synthetic note."),), synthetic=True)
    st.session_state.saved_revision = loaded.revision if loaded else 0
    if loaded and loaded.draft.sources:
        contents, failed = restore_sources(profile, loaded.draft.sources)
        st.session_state[prefix + "_evidence"] = contents
        st.session_state[prefix + "_unavailable_sources"] = failed
        st.session_state[prefix + "_source_details_on_resume"] = True

draft = st.session_state.draft
st.session_state["_monthly_source_details_managed"] = True
draft, blocks = render_guided_source_manager(draft, {b.key: b for b in draft.blocks}, prefix,
    _field, _apply_prepared, _keep_missing_sources, assets={})
# This cookie is only set by a synthetic browser case. Keep the server running
# briefly after a selection changes so that case can press the real form while
# its new fields are visible but the selection rerun is still in flight.
if st.context.cookies.get('inspection_slow_selection') == '1':
    selected = st.session_state.get(prefix + '_inspection_review_selected')
    prior_selection = st.session_state.get('_qa_inspection_prior_selection')
    st.session_state['_qa_inspection_prior_selection'] = selected
    if selected and prior_selection and selected != prior_selection:
        time.sleep(2.5)
draft = replace(draft, blocks=tuple(blocks.values()))
st.session_state.draft = draft
# Exercise recovery of an already manually edited table. This test-only seam
# is inside the disposable synthetic host, not the production editor.
block = next(item for item in draft.blocks if item.key == "activity_summary")
matches = [(i, j) for i, table in enumerate(block.extra_tables) for j, row in enumerate(table.rows)
           if len(row) == 6 and row[1] == "DRIVE-1" and row[3] == "26"]
if st.button("QA simulate a manual inspection edit", disabled=len(matches) != 1):
    i, j = matches[0]
    tables = list(block.extra_tables)
    rows = list(tables[i].rows)
    rows[j] = (*rows[j][:3], "27", *rows[j][4:])
    tables[i] = replace(tables[i], rows=tuple(rows))
    updated = replace(block, extra_tables=tuple(tables))
    st.session_state.draft = replace(draft, blocks=tuple(updated if b.key == block.key else b for b in draft.blocks))
    st.rerun()
if st.button("Save synthetic report"):
    saved = library.save_snapshot(draft, expected_revision=st.session_state.saved_revision)
    st.session_state.saved_revision = saved.revision
loaded = library.load_snapshot(profile.contract, profile.key, period)
value = review.saved(draft)
block = next(item for item in draft.blocks if item.key == "activity_summary")
receipt = {"fingerprint": draft.fingerprint, "sources": len(draft.sources),
    "decisions": len(value["decisions"]) if value else 0,
    "tables": [asdict(table) for item in draft.blocks for table in item.extra_tables], "text": block.text,
    "tables_in": [item.key for item in draft.blocks if item.extra_tables],
    "valid": review.check_binding(draft) is None,
    "saved_fingerprint": loaded.draft.fingerprint if loaded else "", "revision": loaded.revision if loaded else 0,
    "originals_valid": all(sources.source_bytes(profile, source) for source in draft.sources)}
st.html('<span hidden data-inspection-receipt="' + escape(json.dumps(receipt), quote=True) + '"></span>')
if st.button("Generate synthetic Word and PDF"):
    from app import pdf_converter
    from app.monthly_report_docx import generate_report
    pdf_converter.OUTPUT_DIR = base
    pdf_converter.PDF_BACKEND = "libreoffice"
    st.session_state.package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
package = st.session_state.get("package")
if package and package.fingerprint == draft.fingerprint:
    st.download_button("Download synthetic Word", package.docx, "inspection.docx", on_click="ignore")
    if package.pdf:
        st.download_button("Download synthetic PDF", package.pdf, "inspection.pdf", on_click="ignore")
    elif package.pdf_error:
        st.error(package.pdf_error)
_refresh_period_editors_after_commit(prefix)
