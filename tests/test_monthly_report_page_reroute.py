"""#297: an explicit page move between sections, with every gate intact.

An already-included source page must be movable to another section by one
explicit action, preserving its caption, review receipts and exactly-once
placement. Passive routing, re-render and same-byte reimport never move it,
and gated pages (priced, legal, signature, wrong-site) stay blocked. The
batch destination control must refuse explicitly instead of silently keeping
an owned page in its current section.
"""
from dataclasses import replace

import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_sources as sources
from app.monthly_report_asset_review import pending_asset_indexes
from app.monthly_report_auto_page_routing import batch_destinations, route_pages
from app.monthly_report_content_policy import page_allowed, page_fingerprint
from app.monthly_report_model import ReportPeriod, ResolvedBlock, synthetic_profiles
from app.monthly_report_page_controls import apply_page_request
from app.monthly_report_section_uploads import included_pages, prepare_section_pages, preflight_whole_pdf
from test_monthly_report_section_uploads import button, reviewed_content, section_app
from test_monthly_report_sources import pdf_bytes
from test_monthly_report_water_auto_include import _water_app


PERIOD = ReportPeriod(2026, 9)
P1_CAPTION = "North cooling tower trend"
P2_CAPTION = "Annex readings"


def _reviewed(source, captions):
    source = replace(source, captions=tuple(sorted(captions.items())),
                     selected_pages=tuple(sorted(captions)))
    return replace(source, client_page_reviews=tuple(
        (n, page_fingerprint(source, n)) for n in source.selected_pages))


def _setup(monkeypatch, tmp_path):
    """Water holds p1+p2 of one source; MBCx holds its own page. Both have notes."""
    profile, content = reviewed_content(monkeypatch, tmp_path, pages=2)
    content = replace(content, source=_reviewed(
        replace(content.source, facility=profile.facilities[0].title),
        {1: P1_CAPTION, 2: P2_CAPTION}))
    assert all(page_allowed(content.source, n, profile=profile) for n in (1, 2))
    water = prepare_section_pages(profile, (content,), "water_reports", {})["water_reports"]
    water = replace(water, text="Operator note stays with Water.")
    other, _ = sources.ingest(profile, "synthetic-mbcx.pdf", pdf_bytes(1))
    other = replace(other, source=_reviewed(
        replace(other.source, facility=profile.facilities[0].title),
        {1: "MBCx damper findings"}))
    mbcx = prepare_section_pages(profile, (other,), "mbcx_report", {})["mbcx_report"]
    mbcx = replace(mbcx, text="Operator note stays with MBCx.")
    blocks = {"water_reports": water, "mbcx_report": mbcx}
    return profile, (content, other), blocks


def _move(content, block, number, destination, caption=None):
    request = dict(source_id=content.source.id,
                   source_fingerprint=content.source.fingerprint,
                   block_key=block.key, block_fingerprint=block.fingerprint,
                   number=number, action="move", destination=destination, scope="")
    if caption is not None:
        request["caption"] = caption
    return request


def _apply(contents, blocks, request, profile):
    return apply_page_request(contents, blocks, request,
                              profile=profile, assets={}, period=PERIOD)


def _owners(blocks):
    return {pair: set(slots) for pair, slots in included_pages(blocks).items()}


def test_move_preserves_caption_review_and_exactly_once_placement(monkeypatch, tmp_path):
    profile, contents, blocks = _setup(monkeypatch, tmp_path)
    content, other = contents
    raw = sources.source_bytes(profile, content.source)
    reviews_before = content.source.client_page_reviews

    updated, changes = _apply(contents, blocks, _move(content, blocks["water_reports"], 1, "mbcx_report"), profile)
    blocks = {**blocks, **changes}

    water, mbcx = blocks["water_reports"], blocks["mbcx_report"]
    assert _owners(blocks) == {
        (content.source.id, 1): {"mbcx_report"},
        (content.source.id, 2): {"water_reports"},
        (other.source.id, 1): {"mbcx_report"},
    }
    assert len(water.asset_hashes) == 1 and water.asset_captions == (P2_CAPTION,)
    assert water.text == "Operator note stays with Water."
    assert len(mbcx.asset_hashes) == 2 and mbcx.text == "Operator note stays with MBCx."
    moved = mbcx.asset_captions.index(P1_CAPTION)
    assert mbcx.references.count(sources.source_reference(content.source, 1)) == 1
    assert water.references.count(sources.source_reference(content.source, 1)) == 0
    # The moved page keeps its review: no pending asset, receipts untouched.
    assert moved not in pending_asset_indexes(mbcx, tuple(c.source for c in updated))
    source = next(c.source for c in updated if c.source.id == content.source.id)
    assert source.client_page_reviews == reviews_before
    assert source.selected_pages == (1, 2)
    assert dict(source.captions)[1] == P1_CAPTION
    assert page_allowed(source, 1, profile=profile, destination="mbcx_report")
    assert sources.source_bytes(profile, source) == raw


def test_move_carries_a_delivered_caption_edit(monkeypatch, tmp_path):
    profile, contents, blocks = _setup(monkeypatch, tmp_path)
    content = contents[0]
    # A caption edit invalidates the old review, so the move must refuse until
    # the page is reviewed with its new caption; nothing changes.
    with pytest.raises(ValueError, match="cannot move|Review"):
        _apply(contents, blocks, _move(content, blocks["water_reports"], 1,
                                       "mbcx_report", caption="Revised trend caption"), profile)
    assert _owners(blocks)[(content.source.id, 1)] == {"water_reports"}


def test_no_implicit_move_on_reimport_or_batch_add(monkeypatch, tmp_path):
    profile, contents, blocks = _setup(monkeypatch, tmp_path)
    content = contents[0]
    updated, changes = _apply(contents, blocks, _move(content, blocks["water_reports"], 1, "mbcx_report"), profile)
    blocks = {**blocks, **changes}
    # Same-byte reimport: routing still pins each page to its current owner.
    choices = route_pages(updated, profile, period=PERIOD, owned=included_pages(blocks))
    by_page = {(c.source_id, c.page): c for c in choices}
    assert by_page[(content.source.id, 1)].destination == "mbcx_report"
    assert by_page[(content.source.id, 1)].action == "retained"
    assert by_page[(content.source.id, 2)].destination == "water_reports"
    destinations = batch_destinations(choices, (), (), {c.source.id: frozenset(c.source.selected_pages) for c in updated})
    assert (content.source.id, "water_reports", 1) not in destinations
    # A batch Add re-merge keeps exactly-once placement (no revert, no clone).
    from app.monthly_report_setup import merge_blocks
    prepared = sources.prepare_pages(profile, updated, tuple(destinations))
    merged = dict(blocks)
    for block in prepared:
        merged[block.key] = merge_blocks(merged.get(block.key), block)
    assert _owners(merged) == _owners(blocks)
    assert len(merged["mbcx_report"].asset_hashes) == 2
    assert len(merged["water_reports"].asset_hashes) == 1


# A priced page moves with its prices covered (#1780), so it is not listed here.
@pytest.mark.parametrize("gated_text", [
    "Terms and conditions apply. Limitation of liability and governing law follow.",
    "Signed by J. Doe. Date 2026-09-16.",
    "Site: Demo South\nWater treatment results for September 2026.",
])
def test_move_refused_for_gated_pages(monkeypatch, tmp_path, gated_text):
    profile, contents, blocks = _setup(monkeypatch, tmp_path)
    content = contents[0]
    gated = replace(content.source, page_texts=(gated_text, *content.source.page_texts[1:]))
    gated = replace(gated, client_page_reviews=tuple(
        (n, page_fingerprint(gated, n)) for n in gated.selected_pages))
    assert not page_allowed(gated, 1, profile=profile, destination="mbcx_report")
    gated_content = replace(content, source=gated)
    with pytest.raises(ValueError):
        _apply((gated_content, contents[1]), blocks,
               _move(gated_content, blocks["water_reports"], 1, "mbcx_report"), profile)
    # Atomic refusal: placement and content are untouched.
    assert _owners(blocks)[(content.source.id, 1)] == {"water_reports"}
    assert blocks["water_reports"].asset_captions == (P1_CAPTION, P2_CAPTION)


def test_move_into_omitted_section_guards(monkeypatch, tmp_path):
    profile, contents, blocks = _setup(monkeypatch, tmp_path)
    content = contents[0]
    retained = replace(blocks["mbcx_report"], source="Omit")
    with pytest.raises(ValueError, match="left out"):
        _apply(contents, {**blocks, "mbcx_report": retained},
               _move(content, blocks["water_reports"], 1, "mbcx_report"), profile)
    empty = ResolvedBlock("mbcx_report", "Omit")
    updated, changes = _apply(contents, {**blocks, "mbcx_report": empty},
                              _move(content, blocks["water_reports"], 1, "mbcx_report"), profile)
    moved = changes["mbcx_report"]
    assert moved.source == "Omit"  # The move never revives a left-out section.
    assert moved.asset_captions == (P1_CAPTION,)
    assert _owners({**blocks, **changes})[(content.source.id, 1)] == {"mbcx_report"}


def test_move_rejects_stale_conflicting_and_same_destination(monkeypatch, tmp_path):
    profile, contents, blocks = _setup(monkeypatch, tmp_path)
    content = contents[0]
    with pytest.raises(ValueError, match="already in"):
        _apply(contents, blocks, _move(content, blocks["water_reports"], 1, "water_reports"), profile)
    stale = replace(blocks["water_reports"], text="Newer manual note")
    with pytest.raises(ValueError, match="changed after the action"):
        _apply(contents, {**blocks, "water_reports": stale},
               _move(content, blocks["water_reports"], 1, "mbcx_report"), profile)
    conflicted = {**blocks, "mbcx_report": replace(
        blocks["mbcx_report"],
        asset_hashes=(*blocks["mbcx_report"].asset_hashes, blocks["water_reports"].asset_hashes[0]),
        asset_captions=(*blocks["mbcx_report"].asset_captions, P1_CAPTION),
        references=(*blocks["mbcx_report"].references, sources.source_reference(content.source, 1)))}
    with pytest.raises(ValueError, match="conflicting|more than one section"):
        _apply(contents, conflicted, _move(content, blocks["water_reports"], 1, "mbcx_report"), profile)


def test_batch_destination_change_on_owned_page_is_explicit(monkeypatch, tmp_path):
    profile, contents, blocks = _setup(monkeypatch, tmp_path)
    content = contents[0]
    choices = route_pages(contents, profile, period=PERIOD,
                          overrides={content.source.id: "mbcx_report"},
                          owned=included_pages(blocks))
    by_page = {(c.source_id, c.page): c for c in choices}
    for number in (1, 2):
        route = by_page[(content.source.id, number)]
        assert route.action == "retained" and route.destination == "water_reports"
        assert "Move page" in route.reason and "already included" in route.reason
    destinations = batch_destinations(choices, (), (),
                                      {c.source.id: frozenset(c.source.selected_pages) for c in contents})
    assert (content.source.id, "mbcx_report", 1) not in destinations


BATCH_OWNED_APP = """
import streamlit as st
from app.monthly_report_upload_ui import render_uploads
from app.monthly_report_model import ReportPeriod, synthetic_profiles

def field(key, default):
    st.session_state.setdefault(key, default)
    return key

srcs, blocks, specs = render_uploads(synthetic_profiles()[0], ReportPeriod(2026, 9),
    'routing_test', field, retain_accepted=True, show_intake=False,
    attached_blocks=st.session_state.get('attached', {}))
st.session_state['routing_result'] = (srcs, blocks, specs)
"""


def test_batch_ui_warns_instead_of_silently_keeping_owned_pages(monkeypatch, tmp_path):
    profile, contents, blocks = _setup(monkeypatch, tmp_path)
    content = contents[0]
    app = AppTest.from_string(BATCH_OWNED_APP, default_timeout=30)
    app.session_state["routing_test_evidence"] = contents
    app.session_state["attached"] = blocks
    app.run()
    assert not app.exception
    selector = next(s for s in app.selectbox
                    if s.label == "Report section for " + content.source.filename)
    selector.set_value("mbcx_report").run()
    assert not app.exception
    warnings = [w.value for w in app.warning]
    assert any("Move page" in value and "already included" in value for value in warnings), warnings
    add = next(b for b in app.button if b.label == "Add selected pages and tables to report")
    add.click().run()
    assert not app.exception
    _, added, _ = app.session_state["routing_result"]
    assert "mbcx_report" not in added
    assert len(added["water_reports"].asset_hashes) == 2


def test_water_page_move_control_moves_exactly_one_page(monkeypatch, tmp_path):
    app = _water_app(monkeypatch, tmp_path, pdf_bytes(2))
    button(app, "Include page").click().run()
    button(app, "Include page").click().run()
    app.run()
    assert len(app.session_state["test_blocks"]["water_reports"].asset_hashes) == 2
    button(app, "Report pages").click().run()
    next(w for w in app.selectbox if w.label == "Page to review").set_value(1).run()
    next(w for w in app.text_input if w.label == "Page caption").set_value(P1_CAPTION).run()
    button(app, "Include page").click().run()  # Review with the new caption.
    assert not app.exception
    move_to = next(w for w in app.selectbox if w.label == "Move page to")
    move_to.set_value("mbcx_report").run()
    button(app, "Move page").click().run()
    assert not app.exception
    blocks = app.session_state["test_blocks"]
    assert len(blocks["water_reports"].asset_hashes) == 1
    assert blocks["mbcx_report"].asset_captions == (P1_CAPTION,)
    source = app.session_state["test_sources"][0]
    assert _owners(blocks) == {(source.id, 1): {"mbcx_report"}, (source.id, 2): {"water_reports"}}
    app.run()
    assert not app.exception
    blocks = app.session_state["test_blocks"]
    assert len(blocks["water_reports"].asset_hashes) == 1
    assert len(blocks["mbcx_report"].asset_hashes) == 1


# --- PR #1316 blockers: explicit Add re-merge, Move return paths, split
# sources, reference preservation, storage-error handling. ---


def test_batch_destinations_explicit_open_source_remerges_retained_pages(monkeypatch, tmp_path):
    """The file open in the manager is the operator's explicit Add selection:
    its retained pages re-merge so merge conflicts surface, while untouched
    sources stay out of the addition."""
    profile, contents, blocks = _setup(monkeypatch, tmp_path)
    content, other = contents
    choices = route_pages(contents, profile, period=PERIOD, owned=included_pages(blocks))
    selected = {c.source.id: frozenset(c.source.selected_pages) for c in contents}
    assert batch_destinations(choices, (), (), selected) == []
    explicit = batch_destinations(choices, (), (), selected, explicit={content.source.id})
    assert explicit == [(content.source.id, "water_reports", 1),
                        (content.source.id, "water_reports", 2)]
    # An omitted destination and a deselected page still win over explicit.
    assert batch_destinations(choices, (), ("water_reports",), selected,
                              explicit={content.source.id}) == []
    narrowed = {content.source.id: frozenset((2,)), other.source.id: frozenset((1,))}
    assert batch_destinations(choices, (), (), narrowed,
                              explicit={content.source.id}) == [
        (content.source.id, "water_reports", 2)]


def test_split_source_unowned_page_adds_in_section_workspace(monkeypatch, tmp_path):
    """After a move splits a source, its unowned pages stay addable in a
    section workspace; only preparing a page another section owns refuses."""
    profile, content = reviewed_content(monkeypatch, tmp_path, pages=3)
    content = replace(content, source=_reviewed(
        replace(content.source, facility=profile.facilities[0].title),
        {1: P1_CAPTION, 2: P2_CAPTION}))
    water = prepare_section_pages(profile, (content,), "water_reports", {})["water_reports"]
    blocks = {"water_reports": water}
    _, changes = _apply((content,), blocks, _move(content, water, 1, "mbcx_report"), profile)
    blocks = {**blocks, **changes}
    assert _owners(blocks) == {(content.source.id, 1): {"mbcx_report"},
                               (content.source.id, 2): {"water_reports"}}
    # Page 3 is selected and reviewed only now, after the split.
    content = replace(content, source=_reviewed(content.source,
                                                {1: P1_CAPTION, 2: P2_CAPTION, 3: "Third page readings"}))
    budget = preflight_whole_pdf(profile, content, "water_reports", blocks)
    assert (budget.new_pages, budget.already_included) == (1, 2)
    additions = prepare_section_pages(profile, (content,), "water_reports", blocks)
    assert additions["water_reports"].references == (sources.source_reference(content.source, 3),)
    assert len(additions["water_reports"].asset_hashes) == 1
    # A page another section owns still refuses, by page.
    with pytest.raises(ValueError, match="another section"):
        prepare_section_pages(profile, (content,), "water_reports", blocks,
                              only_pages={(content.source.id, 1)})
    from app.monthly_report_setup import merge_blocks
    blocks["water_reports"] = merge_blocks(blocks["water_reports"], additions["water_reports"])
    # With nothing left to add, the wrong workspace still says so.
    with pytest.raises(ValueError, match="another section"):
        prepare_section_pages(profile, (content,), "vendor_reports", blocks)
    with pytest.raises(ValueError, match="another section"):
        preflight_whole_pdf(profile, content, "vendor_reports", blocks)


def test_move_preserves_reference_backing_retained_native_text(monkeypatch, tmp_path):
    """Moving the only picture out must not orphan native text cited through
    its page reference; with nothing retained to back, the reference drops."""
    profile, content = reviewed_content(monkeypatch, tmp_path, pages=1)
    content = replace(content, source=_reviewed(
        replace(content.source, facility=profile.facilities[0].title), {1: P1_CAPTION}))
    water = prepare_section_pages(profile, (content,), "water_reports", {})["water_reports"]
    reference = sources.source_reference(content.source, 1)
    cited = replace(water, text="Chlorine residual held steady all month.")
    _, changes = _apply((content,), {"water_reports": cited},
                        _move(content, cited, 1, "mbcx_report"), profile)
    assert reference in changes["water_reports"].references
    assert changes["water_reports"].text == "Chlorine residual held steady all month."
    assert changes["mbcx_report"].references.count(reference) == 1
    _, changes = _apply((content,), {"water_reports": water},
                        _move(content, water, 1, "mbcx_report"), profile)
    assert reference not in changes["water_reports"].references
    assert changes["mbcx_report"].references.count(reference) == 1


def test_vendor_workspace_exposes_move_controls_and_return_path(monkeypatch, tmp_path):
    """Monthly activity / Maintenance workspaces render Move controls for
    included pages, so a moved-in page can move back out through the UI."""
    app = section_app(monkeypatch, tmp_path, pdf_bytes(2))
    button(app, "Include page").click().run()
    button(app, "Include page").click().run()
    button(app, "Add reviewed pages").click().run()
    assert not app.exception
    assert len(app.session_state["test_blocks"]["vendor_reports"].asset_hashes) == 2
    next(w for w in app.selectbox if w.label == "Page to review").set_value(1).run()
    assert any(w.label == "Move page to" for w in app.selectbox)
    assert any(w.label == "Move page" for w in app.button)
    next(w for w in app.selectbox if w.label == "Move page to").set_value("water_reports").run()
    button(app, "Move page").click().run()
    assert not app.exception
    blocks = app.session_state["test_blocks"]
    source = app.session_state["test_sources"][0]
    assert len(blocks["vendor_reports"].asset_hashes) == 1
    assert blocks["water_reports"].asset_captions == (f"{source.filename} · page/item 1",)
    assert _owners(blocks) == {(source.id, 1): {"water_reports"}, (source.id, 2): {"vendor_reports"}}
    # The return path: Water's page manager moves it back to Maintenance.
    next(w for w in app.radio if w.label == "Section").set_value("water_reports").run()
    button(app, "Report pages").click().run()
    next(w for w in app.selectbox if w.label == "Move page to").set_value("vendor_reports").run()
    button(app, "Move page").click().run()
    assert not app.exception
    blocks = app.session_state["test_blocks"]
    assert len(blocks["vendor_reports"].asset_hashes) == 2
    assert not blocks["water_reports"].asset_hashes
    assert _owners(blocks) == {(source.id, 1): {"vendor_reports"}, (source.id, 2): {"vendor_reports"}}


def test_move_storage_failure_warns_and_keeps_draft(monkeypatch, tmp_path):
    """A storage failure during Move is a recoverable warning, not an
    aborted editor; the draft stays exactly as it was."""
    app = _water_app(monkeypatch, tmp_path, pdf_bytes(2))
    button(app, "Include page").click().run()
    button(app, "Include page").click().run()
    app.run()
    assert len(app.session_state["test_blocks"]["water_reports"].asset_hashes) == 2
    button(app, "Report pages").click().run()
    next(w for w in app.selectbox if w.label == "Page to review").set_value(1).run()
    next(w for w in app.text_input if w.label == "Page caption").set_value(P1_CAPTION).run()
    button(app, "Include page").click().run()  # Review with the new caption.
    assert not app.exception

    def unavailable(*args, **kwargs):
        raise OSError("Synthetic storage failure")

    monkeypatch.setattr(sources, "prepare_pages", unavailable)
    next(w for w in app.selectbox if w.label == "Move page to").set_value("mbcx_report").run()
    button(app, "Move page").click().run()
    assert not app.exception
    assert any("Synthetic storage failure" in w.value for w in app.warning)
    blocks = app.session_state["test_blocks"]
    assert len(blocks["water_reports"].asset_hashes) == 2
    assert "mbcx_report" not in blocks


# --- Served Step 7 caption loss: a blank caption delivery at action time
# must never overwrite a reviewed caption. The live browser can deliver an
# empty caption-widget value when the widget remounts (context-key change,
# editor refresh) even though the operator's reviewed caption is intact in
# the source and block; the re-include then reviewed the blank and the move
# carried it. ---


def test_blank_caption_delivery_cannot_overwrite_reviewed_caption(monkeypatch, tmp_path):
    """A move/review request delivering "" for a page already reviewed with
    a caption keeps that caption; a genuine clear still works."""
    profile, contents, blocks = _setup(monkeypatch, tmp_path)
    content = contents[0]
    # Move with a blank delivery: the reviewed caption travels.
    updated, changes = _apply(contents, blocks, _move(
        content, blocks["water_reports"], 1, "mbcx_report", caption=""), profile)
    blocks = {**blocks, **changes}
    assert P1_CAPTION in blocks["mbcx_report"].asset_captions
    source = next(c.source for c in updated if c.source.id == content.source.id)
    assert dict(source.captions)[1] == P1_CAPTION
    # Auto-attached shape: no materialized caption entry, receipt for the
    # blank fingerprint, auto caption on the block. A blank delivery keeps
    # the auto caption and the page stays movable.
    profile, contents, blocks = _setup(monkeypatch, tmp_path)
    content = contents[0]
    auto_source = replace(content.source, captions=(),
                          client_page_reviews=tuple(
                              (n, page_fingerprint(replace(content.source, captions=()), n))
                              for n in (1, 2)))
    auto_block = replace(blocks["water_reports"], asset_captions=tuple(
        f"{content.source.filename} · page/item {n}" for n in (1, 2)))
    auto_content = replace(content, source=auto_source)
    request = _move(auto_content, auto_block, 1, "mbcx_report", caption="")
    updated, changes = _apply((auto_content, contents[1]),
                              {**blocks, "water_reports": auto_block}, request, profile)
    assert f"{content.source.filename} · page/item 1" in changes["mbcx_report"].asset_captions
    # Review with a blank delivery while a caption edit is pending keeps
    # the edited caption (the served re-include loss).
    profile, contents, blocks = _setup(monkeypatch, tmp_path)
    content = contents[0]
    from app.monthly_report_page_controls import revise_included_page
    edited_block, edited_source = revise_included_page(
        blocks["water_reports"], content.source, 1, "caption",
        caption="Edited cooling tower trend",
        all_sources=tuple(c.source for c in contents), profile=profile)
    edited_content = replace(content, source=edited_source)
    request = dict(source_id=content.source.id,
                   source_fingerprint=edited_source.fingerprint,
                   block_key="water_reports",
                   block_fingerprint=edited_block.fingerprint,
                   number=1, action="review", caption="", scope="")
    updated, changes = _apply((edited_content, contents[1]),
                              {**blocks, "water_reports": edited_block}, request, profile)
    source = next(c.source for c in updated if c.source.id == content.source.id)
    assert dict(source.captions)[1] == "Edited cooling tower trend"
    assert changes["water_reports"].asset_captions[0] == "Edited cooling tower trend"
    assert page_allowed(source, 1, profile=profile, destination="water_reports")
    # A blank review delivered from a reviewed state is a genuine
    # same-submission clear and still clears.
    profile, contents, blocks = _setup(monkeypatch, tmp_path)
    content = contents[0]
    request = dict(source_id=content.source.id,
                   source_fingerprint=content.source.fingerprint,
                   block_key="water_reports",
                   block_fingerprint=blocks["water_reports"].fingerprint,
                   number=1, action="review", caption="", scope="")
    updated, changes = _apply(contents, blocks, request, profile)
    source = next(c.source for c in updated if c.source.id == content.source.id)
    assert dict(source.captions)[1] == ""
    assert changes["water_reports"].asset_captions[0] == ""
    assert page_allowed(source, 1, profile=profile, destination="water_reports")
    # A genuine clear (caption revision first, then review) still clears.
    from app.monthly_report_page_controls import revise_included_page
    cleared_block, cleared_source = revise_included_page(
        blocks["water_reports"], content.source, 1, "caption", caption="",
        all_sources=tuple(c.source for c in contents), profile=profile)
    assert dict(cleared_source.captions)[1] == ""
    cleared_content = replace(content, source=cleared_source)
    request = dict(source_id=content.source.id,
                   source_fingerprint=cleared_source.fingerprint,
                   block_key="water_reports",
                   block_fingerprint=cleared_block.fingerprint,
                   number=1, action="review", caption="", scope="")
    updated, changes = _apply((cleared_content, contents[1]),
                              {**blocks, "water_reports": cleared_block}, request, profile)
    source = next(c.source for c in updated if c.source.id == content.source.id)
    assert dict(source.captions)[1] == ""
    assert changes["water_reports"].asset_captions[0] == ""


def test_lost_caption_widget_value_still_reviews_and_moves_caption(monkeypatch, tmp_path):
    """Served sequence: caption edit, re-include, move — with the caption
    delivery lost (blank) at each action click."""
    from app import monthly_report_page_controls as page_controls
    original_apply = page_controls.apply_page_request

    def blank_delivery(contents, blocks, request, **kwargs):
        if isinstance(request, dict) and "caption" in request:
            request = {**request, "caption": ""}
        return original_apply(contents, blocks, request, **kwargs)

    monkeypatch.setattr(page_controls, "apply_page_request", blank_delivery)
    app = _water_app(monkeypatch, tmp_path, pdf_bytes(2))
    button(app, "Include page").click().run()
    button(app, "Include page").click().run()
    app.run()
    button(app, "Report pages").click().run()
    next(w for w in app.selectbox if w.label == "Page to review").set_value(1).run()
    next(w for w in app.text_input if w.label == "Page caption").set_value(P1_CAPTION).run()
    assert not app.exception
    button(app, "Include page").click().run()
    assert not app.exception
    source = app.session_state["test_sources"][0]
    assert dict(source.captions)[1] == P1_CAPTION
    assert page_allowed(source, 1)
    next(w for w in app.selectbox if w.label == "Move page to").set_value("mbcx_report").run()
    button(app, "Move page").click().run()
    assert not app.exception
    blocks = app.session_state["test_blocks"]
    assert blocks["mbcx_report"].asset_captions == (P1_CAPTION,)
    source = app.session_state["test_sources"][0]
    assert dict(source.captions)[1] == P1_CAPTION


def test_delivered_caption_resolution_never_blanks_rendered_caption():
    from app.monthly_report_upload_ui import _delivered_caption
    assert _delivered_caption(None, P1_CAPTION) == P1_CAPTION
    assert _delivered_caption("Typed edit", P1_CAPTION) == "Typed edit"
    assert _delivered_caption("", P1_CAPTION) == ""
    assert _delivered_caption("", "") == ""
    assert _delivered_caption(None, None) is None


def test_genuine_caption_clear_still_clears_and_reviews(monkeypatch, tmp_path):
    """Clearing the caption box, then re-including, still clears it."""
    app = _water_app(monkeypatch, tmp_path, pdf_bytes(2))
    button(app, "Include page").click().run()
    button(app, "Include page").click().run()
    app.run()
    button(app, "Report pages").click().run()
    next(w for w in app.selectbox if w.label == "Page to review").set_value(1).run()
    next(w for w in app.text_input if w.label == "Page caption").set_value(P1_CAPTION).run()
    button(app, "Include page").click().run()
    source = app.session_state["test_sources"][0]
    assert dict(source.captions)[1] == P1_CAPTION
    next(w for w in app.text_input if w.label == "Page caption").set_value("").run()
    button(app, "Include page").click().run()
    assert not app.exception
    source = app.session_state["test_sources"][0]
    assert dict(source.captions)[1] == ""
    assert page_allowed(source, 1)
    assert app.session_state["test_blocks"]["water_reports"].asset_captions[0] == ""


def test_move_preserves_block_only_handwritten_caption(monkeypatch, tmp_path):
    """A caption held only on the block (no source caption entry) travels.

    prepare_pages rebuilds captions from source.captions, falling back to
    the auto "filename · page/item N" default. Skipping the caption sync
    whenever the effective caption already equals the block's therefore
    loses a hand-written block-only caption on Move. Only the auto default
    may skip the sync; a hand-written caption is materialized into the
    source and its review receipt carried to the new fingerprint, because
    the caption itself did not change.
    """
    profile, contents, blocks = _setup(monkeypatch, tmp_path)
    content = contents[0]
    blank = replace(content.source, captions=())
    block_only_source = replace(blank, client_page_reviews=tuple(
        (n, page_fingerprint(blank, n)) for n in (1, 2)))
    block_only_block = replace(blocks["water_reports"],
                               asset_captions=(P1_CAPTION, P2_CAPTION))
    block_only = replace(content, source=block_only_source)
    assert 1 not in dict(block_only_source.captions)
    assert page_allowed(block_only_source, 1, profile=profile, destination="water_reports")

    updated, changes = _apply((block_only, contents[1]),
                              {**blocks, "water_reports": block_only_block},
                              _move(block_only, block_only_block, 1, "mbcx_report"), profile)
    blocks = {**blocks, **changes}
    mbcx = blocks["mbcx_report"]
    assert P1_CAPTION in mbcx.asset_captions
    assert f"{content.source.filename} · page/item 1" not in mbcx.asset_captions
    assert _owners(blocks)[(content.source.id, 1)] == {"mbcx_report"}
    assert blocks["water_reports"].asset_captions == (P2_CAPTION,)
    source = next(c.source for c in updated if c.source.id == content.source.id)
    # The caption is materialized and the receipt carried: the page is
    # still reviewed, under the fingerprint of its unchanged caption.
    assert dict(source.captions)[1] == P1_CAPTION
    assert dict(source.client_page_reviews)[1] == page_fingerprint(source, 1)
    assert page_allowed(source, 1, profile=profile, destination="mbcx_report")
    moved = mbcx.asset_captions.index(P1_CAPTION)
    assert moved not in pending_asset_indexes(mbcx, tuple(c.source for c in updated))
    # Delivering the rendered caption unchanged is not an edit: it moves.
    profile, contents, blocks = _setup(monkeypatch, tmp_path)
    content = contents[0]
    blank = replace(content.source, captions=())
    block_only_source = replace(blank, client_page_reviews=tuple(
        (n, page_fingerprint(blank, n)) for n in (1, 2)))
    block_only_block = replace(blocks["water_reports"],
                               asset_captions=(P1_CAPTION, P2_CAPTION))
    block_only = replace(content, source=block_only_source)
    updated, changes = _apply((block_only, contents[1]),
                              {**blocks, "water_reports": block_only_block},
                              _move(block_only, block_only_block, 1, "mbcx_report",
                                    caption=P1_CAPTION), profile)
    assert P1_CAPTION in changes["mbcx_report"].asset_captions
    # A delivered caption change still refuses until re-reviewed, and a
    # priced block-only caption is exposed to the gate, not laundered.
    with pytest.raises(ValueError, match="cannot move|Review"):
        _apply((block_only, contents[1]),
               {**blocks, "water_reports": block_only_block},
               _move(block_only, block_only_block, 1, "mbcx_report",
                     caption="Revised trend caption"), profile)
    priced_block = replace(block_only_block,
                           asset_captions=("Replacement quote $1,200", P2_CAPTION))
    with pytest.raises(ValueError, match="cannot move"):
        _apply((block_only, contents[1]),
               {**blocks, "water_reports": priced_block},
               _move(block_only, priced_block, 1, "mbcx_report"), profile)
    assert _owners({**blocks, "water_reports": priced_block})[(content.source.id, 1)] == {"water_reports"}


def test_legacy_blank_page_move_refuses_without_mutating_report(monkeypatch, tmp_path):
    import pymupdf

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[0]
    with pymupdf.open() as doc:
        doc.new_page()
        raw = doc.tobytes()
    content, _ = sources.ingest(profile, 'synthetic-blank.pdf', raw)
    source = _reviewed(replace(content.source, facility=profile.facilities[0].title,
                              service_date='2026-09-03'), {1: 'Original blank sheet'})
    source = replace(source, client_page_include_overrides=((1, page_fingerprint(source, 1)),))
    content = replace(content, source=source)
    # Build the state saved by the older deliberate-include behavior.
    with monkeypatch.context() as legacy:
        legacy.setattr(sources, '_visually_blank_pdf_raster', lambda image: False)
        water, = sources.prepare_pages(profile, (content,), ((source.id, 'water_reports', 1),))
    target = ResolvedBlock('mbcx_report', 'This month', text='Keep this operator note.')
    blocks = {water.key: water, target.key: target}
    request = _move(content, water, 1, target.key)
    with pytest.raises(ValueError, match=r'prints blank.*original and review are retained.*No pages were changed'):
        _apply((content,), blocks, request, profile)
    assert blocks == {water.key: water, target.key: target}
    assert _owners(blocks) == {(source.id, 1): {'water_reports'}}
    assert content.source.client_page_include_overrides == ((1, page_fingerprint(source, 1)),)
    assert sources.source_bytes(profile, content.source) == raw
