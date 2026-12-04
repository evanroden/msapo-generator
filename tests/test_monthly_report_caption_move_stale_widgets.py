"""#297: a stale widget restore must not erase a moved page's caption.

Served Step 7 failure (2026-12-04, 6141ecb): after a captioned Water page
moved to MBCx, its caption box in the MBCx review was empty, the page
showed "changed since its review", and move-back refused with "Not
selected for this report". The render-time readbacks (batch workspace
caption/pages, section-review else-branch caption) consumed widget values
that ``_sync_source_fields`` had declined to refresh: when the canonical
view still matched the source it returned early, so a blank caption /
empty page selection restored after those widgets were unmounted (the
page was delegated to Water, then moved) was consumed as a delivered
operator edit, erasing the caption and deselecting the page.

The fix tracks which widgets each view mounted in its previous pass. A
widget that was not live cannot carry a delivered edit — the browser only
delivers values for mounted inputs — so it is refreshed from the
canonical source before any readback consumes it. Live widgets keep
their delivered values, including a deliberate blank or deselection.

The same served run halted rendering with StreamlitDuplicateElementKey
when both section reviews showed the moved page: the page-context
container key was scoped by source only. It is now scoped by view too.
"""
from io import BytesIO

import pymupdf

from app import monthly_report_upload_ui as ui
from app import monthly_report_qa_fixture as fixture
from app.monthly_report_content_policy import page_allowed, page_fingerprint
from app.monthly_report_editor import _signature
from app.monthly_report_model import ReportPeriod
from app.monthly_report_page_controls import page_asset_index
from app.monthly_report_section_uploads import prepare_section_pages
from test_monthly_report_qa_ui import visit
from test_monthly_report_section_uploads import reviewed_content

CAPTION = "QA caption for Water page one"


def _prefix():
    return "report_guided_" + _signature(
        (fixture.CONTRACT, fixture.profile().key, fixture.PERIOD.key))


def _pdf(pages):
    with pymupdf.open() as pdf:
        for lines in pages:
            page = pdf.new_page()
            y = 60
            for line in lines:
                page.insert_text((50, y), line)
                y += 18
        return pdf.tobytes()


def _water_pdf():
    return _pdf((
        ("Water Treatment Reports",
         "Cooling tower water chemistry - monthly analysis",
         "Site: Demo North",
         "Service date: 2026-09-16",
         "Synthetic north cooling tower sample reviewed.",
         "Conductivity and chlorine residual remain inside the control band.",
         "No corrective dosing change was required this month."),
        ("Technical annex - sampling trend",
         "Site: Demo North",
         "Service date: 2026-09-16",
         "Annex trend values for the north tower.",
         "Week 1 conductivity 1210 uS/cm, week 2 1240 uS/cm, week 3 1235 uS/cm.",
         "Blowdown controller response verified during the visit."),
    ))


def _mbcx_pdf():
    return _pdf((
        ("MBCx Reports",
         "Monitoring-based commissioning findings - air handlers",
         "Site: Demo North",
         "Service date: 2026-09-18",
         "Synthetic damper sequence finding recorded.",
         "AHU-TEST-07 supply fan ran at 42 Hz during the occupied test window.",
         "Trend review shows stable discharge-air temperature control."),
    ))


def _button(app, label):
    return next(w for w in app.button if w.label == label)


def _buttons(app, label):
    return [w for w in app.button if w.label == label]


def _water_source(app):
    draft = app.session_state[_prefix() + "_draft"]
    return next(s for s in draft.sources if s.filename.startswith("QA_297_Water"))


def _drive_to_captioned_water(monkeypatch, tmp_path):
    """Upload both fixtures, include MBCx, confirm details, caption Water p1."""
    water = BytesIO(_water_pdf())
    water.name = "QA_297_Water_Technical.pdf"
    mbcx = BytesIO(_mbcx_pdf())
    mbcx.name = "QA_297_MBCx_Technical.pdf"
    streams = {"Water-treatment files": [water], "MBCx report files": [mbcx]}

    def fake_uploader(name, **kwargs):
        picked = streams.get(name, [])
        return picked if kwargs.get("accept_multiple_files") else (picked[0] if picked else None)

    monkeypatch.setattr(ui.st, "file_uploader", fake_uploader)
    app = visit(monkeypatch, tmp_path)
    _button(app, "Replay synthetic source files").click().run()
    app.run()
    include_all = _buttons(app, "Include all 1 PDF pages")
    if include_all:
        include_all[0].click().run()
    for _ in range(6):
        confirms = _buttons(app, "Use these source details")
        if not confirms:
            break
        confirms[0].click().run()
    src = _water_source(app)
    open_btn = _buttons(app, "Manage source files")
    if open_btn:
        open_btn[0].click().run()
    mgr_picker = next(w for w in app.selectbox if w.key == _prefix() + "_evidence_selected")
    mgr_picker.set_value(src.id).run()
    _button(app, "Report pages").click().run()
    next(w for w in app.selectbox if w.label == "Page to review").set_value(1).run()
    next(w for w in app.text_input if w.label == "Page caption").set_value(CAPTION).run()
    _button(app, "Include page").click().run()
    src = _water_source(app)
    assert dict(src.captions)[1] == CAPTION
    assert page_allowed(src, 1)
    app.run()
    return app, src


def _move_water_p1_to_mbcx(app):
    water_move = next(w for w in app.selectbox
                      if w.label == "Move page to" and "water_reports" in w.key)
    water_move.set_value("mbcx_report").run()
    _button(app, "Move page").click().run()
    app.run()
    src = _water_source(app)
    assert dict(src.captions)[1] == CAPTION
    assert 1 in src.selected_pages
    return src


def test_stale_widget_restore_must_not_erase_caption_or_selection(monkeypatch, tmp_path):
    app, _ = _drive_to_captioned_water(monkeypatch, tmp_path)
    src = _move_water_p1_to_mbcx(app)
    # Simulate the browser lifecycle from the served run: while those
    # widgets were unmounted (delegated / included in another section),
    # Streamlit cleaned up their state; the draft mirror then reseeded
    # stale blank values on remount, with the canonical view still
    # matching the source. AppTest does not model widget cleanup, so
    # reproduce its observable state: keys absent from the live sets,
    # session entries dropped, mirror holding the stale values.
    prefix = _prefix()
    section_p = prefix + "_evidence_section_water_reports_" + src.id
    manager_p = prefix + "_evidence_" + src.id
    stale = {section_p + "_caption_1": "", manager_p + "_caption_1": "",
             manager_p + "_pages": []}
    mirror = dict(app.session_state["report_draft_mirror"])
    mirror.update(stale)
    app.session_state["report_draft_mirror"] = mirror
    for view_p in (section_p, manager_p):
        try:
            live = set(app.session_state[view_p + "_live_widgets"])
        except Exception:
            live = set()
        app.session_state[view_p + "_live_widgets"] = frozenset(
            key for key in live if key not in stale)
    for key, value in stale.items():
        app.session_state[key] = value
    app.run()
    src = _water_source(app)
    assert dict(src.captions).get(1) == CAPTION, "stale blank caption widget erased the caption"
    assert 1 in src.selected_pages, "stale empty pages widget deselected the page"
    assert dict(src.client_page_reviews)[1] == page_fingerprint(src, 1)
    assert page_allowed(src, 1, destination="mbcx_report")
    # Open the MBCx review with the Water review still open: no duplicate
    # key halt, caption visible, no changed-since-review prompt.
    picker = next(w for w in app.selectbox
                  if w.label == "File to review" and "mbcx_report" in w.key)
    picker.set_value(src.id).run()
    for toggle in [w for w in app.toggle if w.label == "Review individual pages"]:
        toggle.set_value(True).run()
    mbcx_rp = [w for w in app.button if w.label == "Report pages" and "mbcx" in w.key]
    if mbcx_rp:
        mbcx_rp[0].click().run()
    assert not app.exception, app.exception
    boxes = [w.value for w in app.text_input if w.label == "Page caption"]
    assert CAPTION in boxes, f"caption box lost the caption: {boxes}"
    assert not [w for w in app.warning if "changed since its review" in w.value]
    # Move back immediately: no re-include needed first.
    target = next(w for w in app.selectbox if w.label == "Move page to" and src.id in w.key
                  and "mbcx" in w.key)
    target.set_value("water_reports").run()
    move_btn = next(w for w in app.button if w.label == "Move page" and src.id in w.key
                    and "mbcx" in w.key)
    move_btn.click().run()
    assert not app.exception, app.exception
    draft = app.session_state[prefix + "_draft"]
    water_block = next(b for b in draft.blocks if b.key == "water_reports")
    assert CAPTION in water_block.asset_captions


def test_genuine_batch_caption_clear_and_deselect_still_apply(monkeypatch, tmp_path):
    app, _ = _drive_to_captioned_water(monkeypatch, tmp_path)
    src = _move_water_p1_to_mbcx(app)
    # The batch widgets are mounted now (delegation flipped after the
    # move), so operator edits through them are delivered edits.
    batch_box = next(w for w in app.text_input
                     if w.key == _prefix() + "_evidence_" + src.id + "_caption_1")
    batch_box.set_value("").run()
    src = _water_source(app)
    assert dict(src.captions).get(1) == "", "genuine clear must still apply"
    pages_box = next(w for w in app.multiselect
                     if w.key == _prefix() + "_evidence_" + src.id + "_pages")
    pages_box.set_value([2]).run()
    src = _water_source(app)
    assert src.selected_pages == (2,), "genuine deselect must still apply"


# --- Inherited report captions survive page switches (PR #1321 review) ---
#
# An attached page's effective caption can be inherited from the report
# block ("Figure 1") while its own source caption is blank (native import,
# picture-editor edit). Refreshing that page's inactive caption widget
# from the per-page source map alone seeded the filename default, and the
# readback then overwrote the inherited report caption merely because the
# operator selected a different page. Inactive widgets must be refreshed
# from the effective caption their view displays.

INHERITED = "Figure 1"

SECTION_APP = '''
import streamlit as st
from app.monthly_report_upload_ui import _render_section_page_review
from app.monthly_report_ui import _field
profile = st.session_state["profile"]
period = st.session_state["period"]
content = st.session_state["evidence"][0]
blocks = st.session_state["blocks"]
revised = _render_section_page_review(
    profile, content, "test_prefix", _field, blocks,
    period=period, auto_include=True, contents=(content,),
    editor_prefix="test_prefix", destination="water_reports")
st.session_state["evidence"] = (revised,)
st.session_state["blocks"] = blocks
'''

BATCH_APP = '''
import streamlit as st
from app.monthly_report_upload_ui import render_uploads
from app.monthly_report_ui import _field
profile = st.session_state["profile"]
period = st.session_state["period"]
st.session_state["test_prefix_evidence"] = st.session_state["evidence"]
srcs, additions, _specs = render_uploads(
    profile, period, "test_prefix", _field,
    attached_blocks=st.session_state["blocks"])
st.session_state["manager_sources"] = srcs
'''


def _inherited_caption_state(monkeypatch, tmp_path):
    """Both pages in Water; page 2's report caption is block-only inherited."""
    from dataclasses import replace
    profile, content = reviewed_content(monkeypatch, tmp_path, pages=2)
    source = replace(content.source, facility=profile.facilities[0].title,
                     captions=((1, INHERITED),), selected_pages=(1, 2))
    source = replace(source, client_page_reviews=tuple(
        (n, page_fingerprint(source, n)) for n in (1, 2)))
    content = replace(content, source=source)
    assert all(page_allowed(source, n, profile=profile) for n in (1, 2))
    block = prepare_section_pages(profile, (content,), "water_reports", {})["water_reports"]
    assert page_asset_index(block, source.id, 2) == 1
    block = replace(block, asset_captions=(INHERITED, INHERITED))
    return profile, content, {"water_reports": block}


def _caption_box(app):
    return next(w for w in app.text_input if w.label == "Page caption")


def test_section_page_switch_preserves_inherited_report_caption(monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest
    profile, content, blocks = _inherited_caption_state(monkeypatch, tmp_path)
    app = AppTest.from_string(SECTION_APP, default_timeout=60)
    app.session_state["profile"] = profile
    app.session_state["period"] = ReportPeriod(2026, 9)
    app.session_state["evidence"] = (content,)
    app.session_state["blocks"] = blocks
    app.session_state["test_prefix_" + content.source.id + "_edit_page_reviews"] = True
    app.run()
    assert not app.exception, app.exception
    page_box = lambda: next(w for w in app.selectbox if w.label == "Page to review")
    page_box().set_value(2).run()
    assert not app.exception, app.exception
    assert _caption_box(app).value == INHERITED
    page_box().set_value(1).run()
    assert not app.exception, app.exception
    page_box().set_value(2).run()
    assert not app.exception, app.exception
    block = app.session_state["blocks"]["water_reports"]
    assert block.asset_captions[1] == INHERITED, \
        "switching pages overwrote the inherited report caption"
    src = app.session_state["evidence"][0].source
    assert dict(src.captions).get(2) != f"{src.filename} · page/item 2"
    assert _caption_box(app).value == INHERITED


def test_batch_page_switch_preserves_inherited_report_caption(monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest
    profile, content, blocks = _inherited_caption_state(monkeypatch, tmp_path)
    app = AppTest.from_string(BATCH_APP, default_timeout=60)
    app.session_state["profile"] = profile
    app.session_state["period"] = ReportPeriod(2026, 9)
    app.session_state["evidence"] = (content,)
    app.session_state["blocks"] = blocks
    app.run()
    assert not app.exception, app.exception
    preview = lambda: next(w for w in app.selectbox if w.label == "Preview page / item")
    preview().set_value(2).run()
    assert not app.exception, app.exception
    assert _caption_box(app).value == INHERITED
    preview().set_value(1).run()
    assert not app.exception, app.exception
    # Page 2's caption widget unmounted while page 1 previewed; simulate
    # the browser cleanup + mirror reseed restoring a stale blank.
    p = "test_prefix_evidence_" + content.source.id
    app.session_state[p + "_caption_2"] = ""
    try:
        live = set(app.session_state[p + "_live_widgets"])
    except Exception:
        live = set()
    app.session_state[p + "_live_widgets"] = frozenset(
        key for key in live if not key.endswith("_caption_2"))
    preview().set_value(2).run()
    assert not app.exception, app.exception
    src = next(s for s in app.session_state["manager_sources"] if s.id == content.source.id)
    assert dict(src.captions).get(2) != "", "stale blank overwrote the inherited caption"
    assert _caption_box(app).value == INHERITED
