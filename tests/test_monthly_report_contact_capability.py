"""#1174 conversion availability: standard contact layout, verifiable design."""
from dataclasses import replace
from zipfile import ZipFile

import pytest
from docx import Document
from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library
from app.monthly_report_contact_capability import can_create_contact_fields
from app.monthly_report_model import ReportDraft, ReportPeriod, default_sections, synthetic_profiles
from scripts.qa_four_slot_recovery_fixture import build_sources
from tests.test_monthly_report_four_slot_recovery import route
from tests.test_monthly_report_source_view_library import prepared, owned
from tests.test_monthly_report_start_import import start_app, save_start


def editor(draft):
    result = AppTest.from_string('''
from dataclasses import replace
import streamlit as st
from app.monthly_report_visual_ui import edit_contacts
from app.monthly_report_ui import _field
current = st.session_state.setdefault('contact_draft', st.session_state['initial'])
block = next(b for b in current.blocks if b.key == 'contact_matrix')
spec = next(b for s in current.sections for b in s.blocks if b.key == block.key)
changed = edit_contacts(current, spec, block, 'contact', {}, _field, show_preview=False)
st.session_state['contact_draft'] = replace(current, blocks=tuple(changed if b.key == changed.key else b for b in current.blocks))
''')
    result.session_state['initial'] = draft
    result.run()
    return result


@pytest.fixture
def imported(monkeypatch, tmp_path):
    first, second = build_sources(tmp_path / 'sources')
    app = start_app(monkeypatch, tmp_path, first)
    route(app)
    return save_start(app), first, second


def test_zero_table_native_design_offers_standard_layout_conversion(imported):
    # #1174 owner decision: a picture-only design with an Organization
    # section now offers conversion; the renderer supplies the standard
    # contact table layout at generation time.
    draft, source, _ = imported
    raw = source.read_bytes()
    assert can_create_contact_fields(draft)
    app = editor(draft)
    assert not app.exception
    checkbox = next(w for w in app.checkbox if w.label == 'Replace this contact page with editable fields')
    checkbox.check().run()
    create = next(b for b in app.button if b.label == 'Create editable contacts')
    assert not create.disabled
    create.click().run()
    assert not app.exception
    changed = next(b for b in app.session_state['contact_draft'].blocks if b.key == 'contact_matrix')
    assert changed.extra_tables and not changed.asset_hashes
    assert source.read_bytes() == raw


def test_builtin_design_keeps_conversion_available():
    draft = ReportDraft(synthetic_profiles()[0], ReportPeriod(2026, 9), 'Synthetic', default_sections(), ())
    assert can_create_contact_fields(draft)


def test_native_plain_table_is_necessary_capability_not_layout_approval(imported, monkeypatch, tmp_path):
    from app import monthly_report_designs as designs
    draft, _, _ = imported
    doc = Document()
    doc.add_table(rows=1, cols=5)
    path = tmp_path / 'native-table.docx'
    doc.save(path)
    monkeypatch.setattr(designs, 'source_for', lambda _: path)
    assert can_create_contact_fields(draft)


def test_unverifiable_native_design_blocks_without_losing_picture(imported, monkeypatch):
    from app import monthly_report_designs as designs
    draft, _, _ = imported
    def refused(_):
        raise ValueError('Synthetic source verification failure')
    monkeypatch.setattr(designs, 'source_for', refused)
    app = editor(draft)
    assert not app.exception
    assert next(b for b in app.button if b.label == 'Create editable contacts').disabled
    assert any('could not be verified' in x.value for x in app.warning)
    assert app.session_state['contact_draft'] == draft


def test_final_conversion_rechecks_capability(imported, monkeypatch):
    from app import monthly_report_contact_capability as capability
    draft, _, _ = imported
    state = {'allowed': True}
    monkeypatch.setattr(capability, 'can_create_contact_fields', lambda _: state['allowed'])
    app = editor(draft)
    next(w for w in app.checkbox if w.label == 'Replace this contact page with editable fields').check().run()
    calls = []
    def changed(_):
        calls.append(1)
        return len(calls) == 1
    monkeypatch.setattr(capability, 'can_create_contact_fields', changed)
    next(b for b in app.button if b.label == 'Create editable contacts').click().run()
    assert not app.exception and len(calls) == 2
    assert app.error
    assert app.session_state['contact_draft'] == draft


@pytest.mark.parametrize('geometry', ['table', 'nested-table', 'drawing-table', 'rowless-table', 'no-table', 'malformed'])
def test_only_direct_plain_native_body_table_enables_conversion(imported, monkeypatch, tmp_path, geometry):
    from app import monthly_report_designs as designs
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from PIL import Image
    from io import BytesIO
    doc = Document()
    if geometry != 'no-table':
        table = doc.add_table(rows=1, cols=5)
        if geometry == 'rowless-table':
            for row in list(table._tbl.findall(qn('w:tr'))):
                table._tbl.remove(row)
        elif geometry == 'nested-table':
            wrapper = OxmlElement('w:sdt')
            content = OxmlElement('w:sdtContent')
            doc._element.body.insert(0, wrapper)
            wrapper.append(content)
            content.append(table._tbl)
        elif geometry == 'drawing-table':
            raw = BytesIO()
            Image.new('RGB', (20, 20), 'navy').save(raw, 'PNG')
            raw.seek(0)
            table.cell(0, 0).paragraphs[0].add_run().add_picture(raw)
    path = tmp_path / 'geometry.docx'
    doc.save(path)
    monkeypatch.setattr(designs, 'source_for', lambda _: path)
    if geometry == 'malformed':
        from lxml import etree
        with ZipFile(path) as z:
            parts = {n: z.read(n) for n in z.namelist()}
        parts['word/document.xml'] = b'<broken'
        with ZipFile(path, 'w') as z:
            for name, raw in parts.items():
                z.writestr(name, raw)
        with pytest.raises(etree.XMLSyntaxError):
            can_create_contact_fields(imported[0])
    else:
        assert can_create_contact_fields(imported[0]) == (geometry == 'table')


def test_saved_verified_source_view_uses_rendition_context(owned):
    from tests.test_monthly_report_source_view_library import save
    save(owned)
    draft = owned[3]
    assert not can_create_contact_fields(draft)


def test_builtin_editor_can_still_create_fields():
    draft = ReportDraft(synthetic_profiles()[0], ReportPeriod(2026, 9), 'Synthetic', default_sections(), ())
    from app.monthly_report_model import ResolvedBlock
    draft = replace(draft, blocks=(ResolvedBlock('contact_matrix', 'This month'),))
    app = editor(draft)
    create = next(b for b in app.button if b.label == 'Create editable contacts')
    assert not create.disabled
    create.click().run()
    assert not app.exception
    contact = next(b for b in app.session_state['contact_draft'].blocks if b.key == 'contact_matrix')
    assert contact.extra_tables


@pytest.mark.parametrize('has_table', [False, True])
def test_pinned_master_uses_verified_working_design(monkeypatch, tmp_path, has_table):
    from app import monthly_report_designs as designs
    from tests.test_monthly_report_designs import master_reference
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    source = master_reference(tmp_path)
    if has_table:
        doc = Document(source)
        doc.add_table(rows=1, cols=5)
        doc.save(source)
    designs.install_master(source, actor='Synthetic Editor', expected_revision=0)
    profile = designs.pin(synthetic_profiles()[0], latest_master=True)
    assert designs.is_master(profile)
    draft = ReportDraft(profile, ReportPeriod(2026, 9), 'Synthetic', default_sections(), ())
    # The master carries an Organization section either way, so the
    # standard contact layout can anchor there (#1174).
    assert can_create_contact_fields(draft)


def test_unverifiable_saved_source_view_disables_conversion_without_changes(owned):
    from tests.test_monthly_report_source_view_library import save
    save(owned)
    path, view, profile, draft = owned
    from app.monthly_report_model import ResolvedBlock
    draft = replace(draft, blocks=(*draft.blocks, ResolvedBlock('contact_matrix', 'This month')))
    # Corrupt the pinned original itself. No stale eligibility result is valid.
    original = library.imported_original(profile.contract, profile.key)
    original.chmod(0o600)
    original.write_bytes(b'changed synthetic original')
    app = editor(draft)
    assert not app.exception
    assert next(b for b in app.button if b.label == 'Create editable contacts').disabled
    assert app.warning
    assert app.session_state['contact_draft'] == draft


def test_picture_only_conversion_generates_standard_contact_table(imported):
    from app.monthly_report_asset_review import approve_all_assets
    from app.monthly_report_docx import assemble_docx
    from app.monthly_report_model import ReportTable
    draft, _, _ = imported
    from app.monthly_report_guided import complete_guided_sections
    draft = complete_guided_sections(draft)
    draft = replace(draft, blocks=tuple(approve_all_assets(b) for b in draft.blocks))
    app = editor(draft)
    next(w for w in app.checkbox if w.label == 'Replace this contact page with editable fields').check().run()
    create = next(b for b in app.button if b.label == 'Create editable contacts')
    assert not create.disabled
    create.click().run()
    assert not app.exception
    converted = app.session_state['contact_draft']
    contact = next(b for b in converted.blocks if b.key == 'contact_matrix')
    row = ('Demo North', 'Engineer', 'Invented Contact', '202-555-0100', '')
    contact = replace(contact, extra_tables=(ReportTable(contact.extra_tables[0].columns, (row,)),))
    converted = replace(converted, blocks=tuple(
        contact if b.key == 'contact_matrix' else b for b in converted.blocks))
    raw = assemble_docx(converted, acknowledged_fingerprint=converted.fingerprint)
    document = Document(__import__('io').BytesIO(raw))
    matches = [table for table in document.tables
               if table.rows and tuple(c.text for c in table.rows[0].cells)
               == ('Facility', 'Role', 'Name', 'Phone', 'Email')]
    assert len(matches) == 1
    assert tuple(c.text for c in matches[0].rows[1].cells) == row


def test_real_imported_native_table_still_allows_creation(monkeypatch, tmp_path):
    from scripts.qa_four_slot_native_contacts import build_native_contact_sources
    first, _ = build_native_contact_sources(tmp_path / 'native-sources')
    app = start_app(monkeypatch, tmp_path, first)
    route(app)
    draft = save_start(app)
    contact = next(b for b in draft.blocks if b.key == 'contact_matrix')
    # Model a picture-only contact page in a design that does have geometry.
    contact = replace(contact, rows=(), extra_tables=())
    draft = replace(draft, blocks=tuple(contact if b.key == contact.key else b for b in draft.blocks))
    assert can_create_contact_fields(draft)
    app = editor(draft)
    next(w for w in app.checkbox if w.label == 'Replace this contact page with editable fields').check().run()
    create = next(b for b in app.button if b.label == 'Create editable contacts')
    assert not create.disabled
    create.click().run()
    assert not app.exception
    changed = next(b for b in app.session_state['contact_draft'].blocks if b.key == 'contact_matrix')
    assert changed.extra_tables and not changed.asset_hashes


@pytest.mark.parametrize('failure', ['missing-document', 'bad-xml'])
def test_broken_native_package_refuses_without_ui_crash(imported, monkeypatch, tmp_path, failure):
    from app import monthly_report_designs as designs
    draft, _, _ = imported
    path = tmp_path / 'broken.docx'
    with ZipFile(path, 'w') as archive:
        archive.writestr('word/document.xml' if failure == 'bad-xml' else 'other.xml', b'<broken')
    monkeypatch.setattr(designs, 'source_for', lambda _: path)
    app = editor(draft)
    assert not app.exception and app.warning
    assert next(b for b in app.button if b.label == 'Create editable contacts').disabled
    assert app.session_state['contact_draft'] == draft
