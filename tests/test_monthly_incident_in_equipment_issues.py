"""A reviewed incident prints in the section the reviewer chose, word for word."""
from dataclasses import replace
from io import BytesIO
from zipfile import ZipFile

import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_sources as sources
from app.monthly_report_checks import preflight
from app.monthly_report_docx import generate_report
from app.monthly_report_followups import problems
from app.monthly_report_model import ReportDraft, ReportPeriod, ResolvedBlock, default_sections, used_source_ids
from app.monthly_report_preview import section_preview_docx
from app.monthly_report_setup import new_month_draft
from app.monthly_report_source_scope import has_incident_excerpt, invalid_incident_excerpt
from tests.conftest import requires_libreoffice
from tests.test_monthly_incident_excerpt_acceptance import (
    DISPUTE, PERIOD, PRICE, PRIVATE, PROFILE, SAFE, STALE, packet)
from tests.test_vendor_payment_technical_excerpt import TECHNICAL, click, source_pdf
from source_manager_open_helper import open_manager
from test_monthly_inspection_report_section import block, only_in, pdf_sections, reopened, word_sections
from test_monthly_report_output_status_ui import _current_output_draft, widget
from test_monthly_report_ui import monthly

NOTE = "Synthetic editor note."
ISSUE = "Condensate pump alarm under observation."
NONE = "No equipment issues this month."
FIND, REMOVE = "Find technical passages", "Remove reviewed passage"
TO_ACTIVITY = "Add reviewed passage to Activity"
TO_ISSUES = "Add reviewed passage to Equipment Performance Issues"
APP = '''
from dataclasses import replace
import streamlit as st
from app.monthly_report_guided import _apply_pending_activity_intake
from app.monthly_report_inspection_review import open_sections
from app.monthly_report_issues import render_issue_cards
from app.monthly_report_ui import _field
from app.monthly_report_vendor_excerpt_ui import render_vendor_excerpt_review
draft = st.session_state.draft
blocks = {b.key: b for b in draft.blocks}
_apply_pending_activity_intake(draft, blocks, 'incident-test', dict(blocks))
draft = replace(draft, blocks=tuple(blocks.values()))
render_vendor_excerpt_review(draft.profile, draft.period, 'incident-test', (st.session_state.content,), blocks,
                             destinations=open_sections(draft))
st.session_state.draft = render_issue_cards(draft, 'incident-test', _field)
'''


def editor(content, *keys, issues=ISSUE, period=PERIOD):
    """The review beside the issue list, for a report printing these sections."""
    sections = tuple(replace(section, included=section.key in keys) for section in default_sections())
    app = AppTest.from_string(APP, default_timeout=30)
    app.session_state.draft = ReportDraft(PROFILE, period, "Synthetic Reviewer", sections, (
        ResolvedBlock("activity_summary", "This month", text=NOTE),
        ResolvedBlock("equipment_issues", "This month", text=issues)), sources=(content.source,), synthetic=True)
    app.session_state.content = content
    app.run()
    assert not app.exception
    return app


def offers(app):
    return [item.label for item in app.button if item.label in (TO_ACTIVITY, TO_ISSUES)]


def accept(app, label):
    click(app, FIND)
    assert all(item.disabled for item in app.button if item.label in (TO_ACTIVITY, TO_ISSUES))
    app.checkbox[0].check().run()
    click(app, label)
    return app.session_state.draft


def test_reviewer_chooses_the_section_and_can_take_the_wording_out(monkeypatch, tmp_path):
    content, _ = packet(monkeypatch, tmp_path)
    app = editor(content, "activity", "issues")
    click(app, FIND)
    assert offers(app) == [TO_ACTIVITY, TO_ISSUES]
    draft = accept(app, TO_ISSUES)
    # The incident record gives no status, so it is not turned into an issue
    # card, and the card beside it does not inherit the incident's review.
    assert block(draft, "equipment_issues").text == SAFE and block(draft, "activity_summary").text == NOTE
    card, = draft.follow_ups
    assert card.text == ISSUE and not card.references and not problems(card, draft)
    assert has_incident_excerpt(draft) and not invalid_incident_excerpt(draft)
    # It can be used once, and not be reworded where it is shown.
    app.run()
    assert not offers(app) and "This wording is already in Equipment Performance Issues." in [
        item.value for item in app.caption]
    assert SAFE in [item.value for item in app.text] and SAFE not in [item.value for item in app.text_area]

    click(app, REMOVE)
    removed = app.session_state.draft
    assert not block(removed, "equipment_issues").text and not block(removed, "equipment_issues").references
    assert removed.follow_ups == draft.follow_ups and removed.sources == draft.sources
    assert not has_incident_excerpt(removed)
    app.run()
    assert SAFE in accept(app, TO_ACTIVITY).blocks[0].text


@pytest.mark.parametrize("printed,offered", [
    (("activity",), [TO_ACTIVITY]), (("issues",), [TO_ISSUES]), (("capital",), [])])
def test_only_printed_sections_are_offered(monkeypatch, tmp_path, printed, offered):
    content, _ = packet(monkeypatch, tmp_path)
    app = editor(content, *printed)
    if offered:
        click(app, FIND)
    else:
        assert FIND not in [item.label for item in app.button]
    assert offers(app) == offered


@pytest.mark.parametrize("paged,activity", [(False, False), (False, True), (True, False)])
def test_whole_editor_places_the_incident_in_each_layout(monkeypatch, tmp_path, paged, activity):
    app = monthly(monkeypatch, tmp_path)
    if not activity:
        widget(app, "checkbox", "Include Monthly Activity Summary in this report").uncheck().run()
    key, draft = _current_output_draft(app)
    wording = SAFE.replace("November", "September")
    content, _ = packet(monkeypatch, tmp_path, profile=draft.profile, service_day="2026-09-12", event=wording)
    app.session_state[key] = replace(draft, sources=(content.source,))
    app.session_state[key.removesuffix("_draft") + "_evidence"] = (content,)
    monkeypatch.setenv("EPC_MONTHLY_PAGED_EDITOR", str(int(paged)))
    app.run()
    go = lambda page: next(item for item in app.button  # noqa: E731
                           if item.key == "monthly_page_jump_" + page).click().run()
    if paged:
        go("sources")
    open_manager(app)
    click(app, FIND)
    assert offers(app) == [TO_ACTIVITY] * activity + [TO_ISSUES]
    next(item for item in app.checkbox if item.label.startswith("I checked the original: this passage")).check().run()
    click(app, TO_ISSUES)
    # The same click settles both the review and the section that received it.
    assert not offers(app) and block(app.session_state[key], "equipment_issues").text == wording
    if paged:
        go("issues")
    assert wording in [item.value for item in app.text] and REMOVE in [item.label for item in app.button]
    click(app, REMOVE)
    assert not block(app.session_state[key], "equipment_issues").text
    assert app.session_state[key].sources == (content.source,)


def test_payment_bearing_vendor_work_stays_in_activity(monkeypatch, tmp_path):
    source, _ = source_pdf(monkeypatch, tmp_path)
    app = editor(sources.SourceContent(source), "activity", "issues", period=ReportPeriod(2026, 9))
    click(app, FIND)
    assert TECHNICAL in [item.value for item in app.text] and offers(app) == [TO_ACTIVITY]


def test_no_issues_statement_and_incident_leave_separately(monkeypatch, tmp_path):
    content, _ = packet(monkeypatch, tmp_path)
    app = editor(content, "issues", issues=NONE)
    assert block(accept(app, TO_ISSUES), "equipment_issues").text == NONE + "\n\n" + SAFE
    app.run()
    click(app, "Remove no-issues statement")
    kept = app.session_state.draft
    assert block(kept, "equipment_issues").text == SAFE and not invalid_incident_excerpt(kept)
    app.run()
    assert "Remove no-issues statement" not in [item.label for item in app.button]
    click(app, REMOVE)
    assert not block(app.session_state.draft, "equipment_issues").text


@requires_libreoffice
def test_incident_prints_once_in_equipment_issues_until_its_source_changes(monkeypatch, tmp_path):
    content, raw = packet(monkeypatch, tmp_path)
    draft = reopened(accept(editor(content, "activity", "issues"), TO_ISSUES))
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf, package.pdf_error
    for printed in (word_sections(package.docx), pdf_sections(package.pdf)):
        for title, text in (("Equipment Performance Issues", SAFE), ("Equipment Performance Issues", ISSUE),
                            ("Activity", NOTE)):
            only_in(printed, title, text)
        assert not any(term in text for text in printed.values() for term in (PRIVATE, DISPUTE, PRICE, STALE, "12,543"))
    # Only the wording leaves the packet: no page, picture or attachment.
    with ZipFile(BytesIO(package.docx)) as archive:
        assert not any(name.startswith(("word/media/", "word/embeddings/")) for name in archive.namelist())
    preview = lambda section: "\n".join(word_sections(section_preview_docx(draft, section)).values())  # noqa: E731
    assert preview("issues").count(SAFE) == 1 and SAFE not in preview("activity")
    assert sources.source_bytes(PROFILE, content.source) == raw

    for stale in (replace(draft, sources=()),
                  replace(draft, sources=(replace(content.source, service_date="2026-10-30"),))):
        check = next(item for item in preflight(stale) if item.code == "incident_excerpt_source")
        assert check.blocking and check.block_key == "equipment_issues"
        with pytest.raises(ValueError, match="incident passage"):
            section_preview_docx(stale, "issues")
        with pytest.raises(ValueError, match="incident passage"):
            generate_report(stale, acknowledged_fingerprint=stale.fingerprint)


def test_next_month_keeps_the_open_issue_but_not_the_incident(monkeypatch, tmp_path):
    content, _ = packet(monkeypatch, tmp_path)
    draft = accept(editor(content, "activity", "issues"), TO_ISSUES)
    assert used_source_ids(draft) == {content.source.id}
    following = new_month_draft(draft, ReportPeriod(2026, 12))
    assert [item.text for item in following.follow_ups] == [ISSUE]
    assert not any(SAFE in item.text for item in following.blocks) and not has_incident_excerpt(following)
    assert not block(following, "equipment_issues").references and not following.sources
