"""Recovery for pre-#1174 picture-only contact drafts.

The source has four deliberately unlabeled organization pictures.  The user
must choose the original contact page; the application must never infer one
from its position or filename.
"""
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from io import BytesIO

from docx import Document
from docx.oxml.ns import qn
from PIL import Image
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library
from app.monthly_report_asset_review import approve_all_assets
from app.monthly_report_model import ReportTable, ResolvedBlock
from scripts.qa_four_slot_recovery_fixture import build_sources
from tests.test_monthly_report_four_slot_recovery import route
from tests.test_monthly_report_start_import import save_start, start_app


def _pixels(raw):
    with Image.open(BytesIO(raw)) as image:
        rgb = image.convert("RGB")
        return rgb.size, sha256(rgb.tobytes()).hexdigest()


def _drawing_pixels(raw):
    document = Document(BytesIO(raw))
    return Counter(
        _pixels(document.part.related_parts[blip.get(qn("r:embed"))].blob)
        for blip in document.element.body.xpath(".//a:blip")
    )


def _legacy_contact_draft(monkeypatch, tmp_path):
    source, _ = build_sources(tmp_path / "sources")
    app = start_app(monkeypatch, tmp_path, source)
    route(app)
    draft = save_start(app)
    original = next(block for block in draft.blocks if block.key == "contact_matrix")
    table = ReportTable(
        ("Facility", "Role", "Name", "Phone", "Email"),
        (("Demo North", "Synthetic engineer", "Morgan Example", "202-555-0199", ""),),
    )
    legacy = replace(
        original,
        source="This month",
        text="Synthetic contact note that must be retained privately.",
        asset_hashes=(),
        asset_captions=(),
        references=(),
        asset_provenance=(),
        asset_instances=(),
        extra_tables=(table,),
    )
    draft = replace(draft, blocks=tuple(legacy if block.key == legacy.key else block
                                        for block in draft.blocks))
    return draft, source, legacy, table


def test_picture_only_legacy_contact_rows_restore_only_the_user_selected_source_page(
        monkeypatch, tmp_path):
    """An old editable-contact draft can regain an output-safe picture page."""
    draft, _, legacy, table = _legacy_contact_draft(monkeypatch, tmp_path)

    # This module is deliberately a separate recovery boundary.  It must use
    # a verified saved original and needs an explicit picture choice.
    from app.monthly_report_contact_recovery import (
        available_contact_page_candidates,
        restore_legacy_contact_page,
    )

    choices = available_contact_page_candidates(draft)
    assert len(choices) == 4
    assets = {}
    restored = restore_legacy_contact_page(draft, legacy, choices[3].id, assets)

    assert restored.asset_hashes and len(restored.references) == 1
    assert restored.rows == () and restored.extra_tables == () and restored.text == ""
    assert restored.contact_recovery is not None
    assert restored.contact_recovery.text == "Synthetic contact note that must be retained privately."
    assert restored.contact_recovery.tables == (table,)
    assert restored.contact_recovery.rows == ()
    assert len(assets) == 1


def test_editor_requires_an_explicit_checked_original_picture_before_recovery(
        monkeypatch, tmp_path):
    """The in-app path does not guess a contact page from four source images."""
    draft, _, _, table = _legacy_contact_draft(monkeypatch, tmp_path)
    editor = AppTest.from_string('''
from dataclasses import replace
import streamlit as st
from app.monthly_report_visual_ui import edit_contacts
from app.monthly_report_ui import _field
draft = st.session_state.setdefault('legacy_draft', st.session_state['initial'])
assets = st.session_state.setdefault('legacy_assets', {})
block = next(block for block in draft.blocks if block.key == 'contact_matrix')
spec = next(spec for section in draft.sections for spec in section.blocks if spec.key == block.key)
updated = edit_contacts(draft, spec, block, 'legacy', assets, _field, show_preview=False)
st.session_state['legacy_draft'] = replace(draft, blocks=tuple(updated if item.key == updated.key else item for item in draft.blocks))
''')
    editor.session_state['initial'] = draft
    editor.run()
    assert not editor.exception
    assert any('no native contact-table geometry' in item.value for item in editor.warning)
    selector = next(item for item in editor.selectbox
                    if item.label == 'Original organization picture to restore')
    assert len(selector.options) == 4
    assert next(item for item in editor.button
                if item.label == 'Restore selected original contact page').disabled
    selector.set_value(selector.options[-1]).run()
    next(item for item in editor.checkbox
         if item.label == 'I checked that this is the original contact page').check().run()
    next(item for item in editor.button
         if item.label == 'Restore selected original contact page').click().run()
    assert not editor.exception
    restored = next(block for block in editor.session_state['legacy_draft'].blocks
                    if block.key == 'contact_matrix')
    assert restored.rows == () and restored.extra_tables == () and restored.text == ''
    assert restored.contact_recovery is not None
    assert restored.contact_recovery.tables == (table,)
    assert len(editor.session_state['legacy_assets']) == 1


def test_picture_confirmation_does_not_carry_to_a_different_candidate(monkeypatch, tmp_path):
    draft, _, _, _ = _legacy_contact_draft(monkeypatch, tmp_path)
    editor = AppTest.from_string('''
import streamlit as st
from app.monthly_report_contact_recovery import render_legacy_contact_recovery
draft = st.session_state['draft']
block = next(item for item in draft.blocks if item.key == 'contact_matrix')
render_legacy_contact_recovery(draft, block, 'legacy', {})
''')
    editor.session_state['draft'] = draft
    editor.run()
    selector = next(item for item in editor.selectbox
                    if item.label == 'Original organization picture to restore')
    checkbox = next(item for item in editor.checkbox
                    if item.label == 'I checked that this is the original contact page')
    checkbox.check().run()
    assert not next(item for item in editor.button
                    if item.label == 'Restore selected original contact page').disabled
    selector.set_value(selector.options[-1]).run()
    assert not next(item for item in editor.checkbox
                    if item.label == 'I checked that this is the original contact page').value
    assert next(item for item in editor.button
                if item.label == 'Restore selected original contact page').disabled


def test_recovered_legacy_contacts_save_reopen_and_generate_native_word_and_pdf(
        monkeypatch, tmp_path):
    """Recovery retains cells privately while the selected original prints once."""
    import pymupdf as fitz
    from app import pdf_converter
    from app.monthly_report_contact_export import contact_payload
    from app.monthly_report_docx import generate_report
    from app.monthly_report_contact_recovery import (
        available_contact_page_candidates,
        restore_legacy_contact_page,
    )

    draft, source, legacy, table = _legacy_contact_draft(monkeypatch, tmp_path)
    expected = _drawing_pixels(source.read_bytes())
    choices = available_contact_page_candidates(draft)
    assets = {}
    restored_contact = restore_legacy_contact_page(draft, legacy, choices[-1].id, assets)
    manual = 'September 2026: TEST ONLY manual activity remains exactly as written.'
    activity = next((block for block in draft.blocks if block.key == 'activity_summary'), None)
    assert activity is None or not activity.text
    if activity is None:
        # A fresh month no longer imports the previous month's activity. The
        # recovery case still needs an explicitly entered activity block.
        activity = ResolvedBlock('activity_summary', 'This month')
        draft = replace(draft, blocks=(*draft.blocks, activity))
    output = replace(
        draft,
        sections=tuple(replace(section, included=section.key in {'organization', 'activity'})
                       for section in draft.sections),
        blocks=tuple(
            restored_contact if block.key == 'contact_matrix' else
            replace(activity, source='This month', text=manual, references=())
            if block.key == 'activity_summary' else block
            for block in draft.blocks
        ),
    )
    output = replace(output, blocks=tuple(approve_all_assets(block) for block in output.blocks))
    saved = library.save_snapshot(output, expected_revision=0, assets=tuple(assets.items()),
                                  entered_editor='Synthetic Reviewer')
    reopened = library.load_snapshot(output.profile.contract, output.profile.key, output.period)
    assert reopened == saved
    contact = next(block for block in reopened.draft.blocks if block.key == 'contact_matrix')
    assert contact.contact_recovery is not None
    assert contact_payload(next(spec for section in reopened.draft.sections for spec in section.blocks
                                if spec.key == 'contact_matrix'), contact) == {
        'schema': 'msapo-contact-cells-v1',
        'notes': 'Synthetic contact note that must be retained privately.',
        'tables': [{'kind': 'extra', 'columns': list(table.columns),
                    'rows': [list(table.rows[0])]}],
    }
    loader = lambda reference: library.read_asset(reopened.draft.profile.contract,
                                                   reopened.draft.profile.key, reference)
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    package = generate_report(reopened.draft, asset_loader=loader,
                              acknowledged_fingerprint=reopened.draft.fingerprint)
    assert package.pdf and not package.pdf_error, package.pdf_error
    assert _drawing_pixels(package.docx) == expected
    word_text = '\n'.join(paragraph.text for paragraph in Document(BytesIO(package.docx)).paragraphs)
    assert word_text.count(manual) == 1
    assert 'Morgan Example' not in word_text and '202-555-0199' not in word_text
    with fitz.open(stream=package.pdf, filetype='pdf') as pdf:
        assert len(pdf) > 0
        text = []
        for page in pdf:
            rendered = page.get_pixmap(alpha=False)
            assert rendered.width > 0 and rendered.height > 0
            text.append(page.get_text())
        pdf_text = '\n'.join(text)
    assert pdf_text.count(manual) == 1
    assert 'Morgan Example' not in pdf_text and '202-555-0199' not in pdf_text


def test_recovered_contact_cells_remain_downloadable_without_reopening_table_editing(
        monkeypatch, tmp_path):
    """The safe picture restoration has a visible, lossless data handoff."""
    from app.monthly_report_contact_recovery import (
        available_contact_page_candidates,
        restore_legacy_contact_page,
    )

    draft, _, legacy, _ = _legacy_contact_draft(monkeypatch, tmp_path)
    assets = {}
    recovered = restore_legacy_contact_page(
        draft, legacy, available_contact_page_candidates(draft)[-1].id, assets)
    draft = replace(draft, blocks=tuple(recovered if block.key == recovered.key else block
                                        for block in draft.blocks))
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_contact_export_ui import render_contact_export
draft = st.session_state['draft']
block = next(block for block in draft.blocks if block.key == 'contact_matrix')
spec = next(spec for section in draft.sections for spec in section.blocks if spec.key == block.key)
render_contact_export(draft, spec, block, 'recovered')
''')
    app.session_state['draft'] = draft
    app.run()
    assert not app.exception
    assert any('prior editable cells and notes are retained privately' in item.value
               for item in app.caption)
    assert any(item.label == 'Download retained contact cells and notes'
               for item in app.get('download_button'))


def test_serialized_recovery_payload_cannot_be_attached_to_visible_or_noncontact_content():
    """Persistence never lets the hidden payload become a geometry bypass."""
    from dataclasses import asdict
    import pytest

    from app.monthly_report_model import LegacyContactRecovery, ResolvedBlock

    payload = LegacyContactRecovery('Private synthetic note', (), ())
    for block in (
        ResolvedBlock('activity_summary', 'This month', contact_recovery=payload),
        ResolvedBlock('contact_matrix', 'This month', text='Visible note', contact_recovery=payload),
        ResolvedBlock('contact_matrix', 'This month', rows=(('visible',),), contact_recovery=payload),
    ):
        with pytest.raises(library.LibraryError, match='Invalid saved report block'):
            library.block_from_dict(asdict(block))


def test_qa_diagnostic_hash_includes_a_populated_recovery_payload():
    from app.monthly_report_model import LegacyContactRecovery, ResolvedBlock
    from app.monthly_report_testing_ui import _hash_generation_part

    base = ResolvedBlock('contact_matrix', 'This month')
    recovered = replace(base, contact_recovery=LegacyContactRecovery('Synthetic retained note'))
    changed = replace(base, contact_recovery=LegacyContactRecovery('Different retained note'))
    assert _hash_generation_part(base) != _hash_generation_part(recovered)
    assert _hash_generation_part(recovered) != _hash_generation_part(changed)


def test_legacy_recovery_rejects_an_original_changed_after_import(monkeypatch, tmp_path):
    from app.monthly_report_contact_recovery import available_contact_page_candidates

    draft, _, legacy, _ = _legacy_contact_draft(monkeypatch, tmp_path)
    original = library.imported_original(draft.profile.contract, draft.profile.key)
    document = Document(original)
    document.add_paragraph("Synthetic replacement after the original was saved.")
    replacement = original.with_name("synthetic-changed.docx")
    document.save(replacement)
    replacement.replace(original)
    with pytest.raises(ValueError, match="changed|original"):
        available_contact_page_candidates(draft)
    assert legacy.extra_tables


def test_legacy_recovery_rejects_a_source_changed_while_reading_the_picture(monkeypatch, tmp_path):
    from app import monthly_report_import as importer
    from app.monthly_report_contact_recovery import available_contact_page_candidates, restore_legacy_contact_page

    draft, _, legacy, _ = _legacy_contact_draft(monkeypatch, tmp_path)
    selected = available_contact_page_candidates(draft)[-1].id
    read_image = importer.read_import_image

    def change_after_read(path, item, **kwargs):
        image = read_image(path, item, **kwargs)
        replacement = path.with_name("synthetic-changed-during-read.docx")
        replacement.write_bytes(path.read_bytes() + b"synthetic changed source")
        replacement.replace(path)
        return image

    monkeypatch.setattr(importer, "read_import_image", change_after_read)
    assets = {}
    with pytest.raises(ValueError, match="changed|original"):
        restore_legacy_contact_page(draft, legacy, selected, assets)
    assert assets == {}
    assert legacy.extra_tables
