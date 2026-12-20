"""A reviewed contact page can fill the built-in layout without becoming a chart."""
from dataclasses import asdict, replace
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace

from docx import Document
from PIL import Image
import pytest

from app.monthly_report_asset_instances import new_asset_instance, with_asset_instances
from app.monthly_report_asset_review import approve_asset
from app.monthly_report_checks import preflight
from app.monthly_report_contact_layout import available, bind
from app.monthly_report_library import block_from_dict, draft_from_dict
from app.monthly_report_model import (
    BlockSpec, Facility, ReportDraft, ReportPeriod, ResolvedBlock, default_sections,
    synthetic_profiles,
)
from tests.conftest import requires_libreoffice


@pytest.fixture
def report(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    data = BytesIO()
    Image.new("RGB", (90, 60), (29, 93, 201)).save(data, format="PNG")
    raw = data.getvalue()
    reference = sha256(raw).hexdigest() + ".png"
    section = default_sections()[0]
    section = replace(section, blocks=tuple(spec for spec in section.blocks
                                             if spec.key in ("org_chart", "contact_matrix")))
    contact = approve_asset(ResolvedBlock("contact_matrix", "This month",
                                          asset_hashes=(reference,)), 0)
    draft = ReportDraft(synthetic_profiles()[0], ReportPeriod(2026, 11), "Synthetic reviewer",
                        (section,), (ResolvedBlock("org_chart", "This month"), contact),
                        synthetic=True)
    return draft, {reference: raw}


def required_chart(draft):
    return any(check.blocking and check.code == "required" and check.block_key == "org_chart"
               for check in preflight(draft))


def replace_contact(draft, contact):
    return replace(draft, blocks=tuple(contact if block.key == "contact_matrix" else block
                                       for block in draft.blocks))


def test_explicit_binding_survives_reopen_without_changing_picture_approval(report):
    draft, _ = report
    assert required_chart(draft) and available(draft)
    bound = bind(draft)
    assert not required_chart(bound)
    assert bound.blocks[1].asset_hashes == draft.blocks[1].asset_hashes
    assert bound.blocks[1].client_asset_reviews == draft.blocks[1].client_asset_reviews
    restored = draft_from_dict(asdict(bound))
    assert restored.fingerprint == bound.fingerprint
    assert not required_chart(restored)


@pytest.mark.parametrize("change", ["new_occurrence", "caption", "other_site", "other_contract", "other_profile", "other_design", "omit", "removed", "revoked"])
def test_changed_picture_occurrence_or_scope_revokes_the_layout_choice(report, change):
    draft, _ = report
    bound = bind(draft)
    contact = bound.blocks[1]
    if change == "new_occurrence":
        contact = with_asset_instances(contact, (new_asset_instance(contact.asset_hashes[0]),))
    elif change == "caption":
        contact = replace(contact, asset_captions=("Changed caption",))
    elif change == "omit":
        contact = replace(contact, source="Omit")
    elif change == "removed":
        contact = replace(contact, asset_hashes=())
    elif change == "revoked":
        contact = replace(contact, client_asset_reviews=(), client_reviewed_fingerprint="")
    elif change == "other_site":
        bound = replace(bound, profile=replace(bound.profile, facilities=(Facility("elsewhere", "Elsewhere"),)))
    elif change == "other_profile":
        bound = replace(bound, profile=replace(bound.profile, key="other-profile"))
    elif change == "other_design":
        bound = replace(bound, profile=replace(bound.profile, template="enfra_builtin:other"))
    else:
        bound = replace(bound, profile=replace(bound.profile, contract="Other synthetic contract"))
    assert required_chart(replace_contact(bound, contact))


def test_old_saved_draft_without_a_receipt_keeps_its_fingerprint(report):
    draft, _ = report
    old = asdict(draft)
    for block in old["blocks"]:
        block.pop("contact_layout_receipt")
    restored = draft_from_dict(old)
    assert restored.fingerprint == draft.fingerprint
    assert required_chart(restored)


def test_contact_receipt_and_page_order_survive_independent_round_trips():
    # The two decisions occupy separate report blocks and must each stay bound
    # to their own content after the schemas are combined.
    contact = ResolvedBlock("contact_matrix", "This month", contact_layout_receipt="a" * 64)
    water = ResolvedBlock("water_reports", "This month", manual_page_order=(("source", 2), ("source", 1)))
    assert block_from_dict(asdict(contact)) == contact
    assert block_from_dict(asdict(water)) == water
    assert replace(contact, contact_layout_receipt="").fingerprint != contact.fingerprint
    assert replace(water, manual_page_order=()).fingerprint != water.fingerprint


@pytest.mark.parametrize("bad", [12, "not-a-receipt", "a" * 63])
def test_invalid_saved_receipt_is_rejected(report, bad):
    from app.monthly_report_library import LibraryError

    draft, _ = report
    saved = asdict(draft)
    saved["blocks"][1]["contact_layout_receipt"] = bad
    with pytest.raises(LibraryError):
        draft_from_dict(saved)


def test_receipt_cannot_be_attached_to_an_unrelated_block(report):
    from app.monthly_report_library import LibraryError

    draft, _ = report
    saved = asdict(draft)
    saved["blocks"][0]["contact_layout_receipt"] = "a" * 64
    with pytest.raises(LibraryError):
        draft_from_dict(saved)


def test_unreviewed_or_ambiguous_contact_and_custom_required_chart_cannot_bind(report):
    draft, _ = report
    contact = draft.blocks[1]
    for altered in (replace(contact, client_asset_reviews=()),
                    replace(contact, asset_hashes=contact.asset_hashes * 2)):
        with pytest.raises(ValueError):
            bind(replace_contact(draft, altered))
    custom = replace(draft.sections[0], blocks=(
        BlockSpec("org_chart", "image_page", True, allowed_sources=("This month",)),
        draft.sections[0].blocks[1],
    ))
    with pytest.raises(ValueError):
        bind(replace(draft, sections=(custom,)))


def test_binding_does_not_bypass_contact_source_warnings(report):
    from app.monthly_report_asset_review import refresh_asset_source_context
    from app.monthly_report_model import ReportSource

    draft, _ = report
    source = ReportSource("a" * 64, "synthetic.pdf", "b" * 64, ".pdf",
                          page_texts=("Synthetic contact page",), selected_pages=())
    ref = f"{source.id}:1:{source.fingerprint}"
    contact = replace(draft.blocks[1], references=(ref,),
                      asset_provenance=((draft.blocks[1].asset_hashes[0], (ref,)),),
                      client_asset_reviews=())
    contact = approve_asset(refresh_asset_source_context(contact, (source,)), 0)
    draft = replace(replace_contact(draft, contact), sources=(source,))
    assert any(check.blocking and check.code == "client_source_page" for check in preflight(draft))
    with pytest.raises(ValueError):
        bind(draft)


def test_stale_warning_callback_does_not_select_a_contact(report, monkeypatch):
    from app import monthly_report_guided as guided, monthly_report_org_warning as warning

    draft, _ = report
    state = {"test_draft": replace(draft, prepared_by="Another reviewer")}
    monkeypatch.setattr(warning, "st", SimpleNamespace(session_state=state))
    monkeypatch.setattr(guided, "_rich_text_scope", lambda prefix: "scope")
    warning.use_reviewed_contacts("test", draft.fingerprint, "scope")
    assert required_chart(state["test_draft"])
    assert "changed" in state["test_chart_warning_notice"]
    warning.use_reviewed_contacts("test", state["test_draft"].fingerprint, "scope")
    assert not required_chart(state["test_draft"])


def test_warning_button_applies_the_decision_through_a_streamlit_rerun(report, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from app import monthly_report_guided as guided

    draft, _ = report
    monkeypatch.setattr(guided, "_rich_text_scope", lambda prefix: "scope")
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_checks import preflight
from app.monthly_report_org_warning import render_required_chart_link
draft = st.session_state["p_draft"]
for check in preflight(draft):
    if check.code == "required" and check.block_key == "org_chart":
        render_required_chart_link(check, draft, "p")
st.write("chart required", any(c.code == "required" and c.block_key == "org_chart" for c in preflight(draft)))
''')
    app.session_state["p_draft"] = draft
    app.run()
    assert not app.exception
    app.button(key="p_warning_contact_layout_" + draft.fingerprint).click().run()
    assert not app.exception
    assert not required_chart(app.session_state["p_draft"])
    app.run()
    assert not required_chart(app.session_state["p_draft"])


@requires_libreoffice
def test_preview_word_and_pdf_show_the_contact_once_with_a_truthful_title(report):
    import pymupdf
    from app.monthly_report_docx import generate_report
    from app.monthly_report_preview import section_preview_docx

    draft, assets = report
    draft = bind(draft)
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint,
                              asset_loader=assets.__getitem__)
    assert package.pdf, package.pdf_error
    for word in (package.docx, section_preview_docx(draft, "organization", asset_loader=assets.__getitem__)):
        document = Document(BytesIO(word))
        assert len(document.inline_shapes) == 1
        assert any("Organization contacts" in paragraph.text for paragraph in document.paragraphs)
        assert not any("Organizational Chart" in paragraph.text for paragraph in document.paragraphs)
    with pymupdf.open(stream=package.pdf, filetype="pdf") as pdf:
        assert sum(len(page.get_image_info()) for page in pdf) == 1
        assert "Organization contacts" in " ".join(page.get_text() for page in pdf)


@requires_libreoffice
def test_compatibility_design_with_a_contact_only_page_does_not_duplicate_it(report, tmp_path):
    import pymupdf
    from docx.shared import Inches
    from app import monthly_report_designs as designs
    from app.monthly_report_docx import generate_report
    from app.monthly_report_preview import section_preview_docx

    draft, assets = report
    source = Document()
    source.add_heading("1. Organizational Chart", 1)
    source.add_paragraph("Facility contacts")
    previous = BytesIO()
    Image.new("RGB", (90, 60), (201, 31, 31)).save(previous, format="PNG")
    source.add_picture(BytesIO(previous.getvalue()), width=Inches(3))
    original = BytesIO()
    source.save(original)
    digest = sha256(original.getvalue()).hexdigest()
    directory = designs._directory(draft.profile.contract)
    directory.mkdir(parents=True)
    (directory / (digest + ".docx")).write_bytes(original.getvalue())
    draft = replace(draft, profile=replace(draft.profile, template=designs.PREFIX + digest))
    draft = bind(draft)
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint,
                              asset_loader=assets.__getitem__)
    assert package.pdf, package.pdf_error
    for word in (package.docx, section_preview_docx(draft, "organization", asset_loader=assets.__getitem__)):
        document = Document(BytesIO(word))
        assert len(document.inline_shapes) == 1
        assert any("Organization contacts" in paragraph.text for paragraph in document.paragraphs)
    with pymupdf.open(stream=package.pdf, filetype="pdf") as pdf:
        assert sum(len(page.get_image_info()) for page in pdf) == 1
