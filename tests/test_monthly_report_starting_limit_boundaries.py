"""Synthetic boundary checks for the Starting Report admission path."""
from hashlib import file_digest
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from docx import Document
from PIL import Image
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_entry_upload as entry
from app import monthly_report_import as importer


@pytest.fixture
def report(tmp_path):
    path = tmp_path / 'synthetic-limit-reference.docx'
    document = Document()
    document.add_heading('Synthetic Monthly Report', 0)
    document.add_heading('Activity Summary', 1)
    document.add_paragraph('Synthetic inspection text')
    table = document.add_table(rows=2, cols=2)
    for cell, text in zip((cell for row in table.rows for cell in row.cells),
                          ('Asset', 'Status', 'Pump', 'Ready')):
        cell.text = text
    document.save(path)
    return path


def digest(path):
    with path.open('rb') as source:
        return file_digest(source, 'sha256').hexdigest()


def test_starting_picker_explains_different_review_and_save_limits(monkeypatch):
    from app.monthly_report_upload_guidance import starting_upload_options

    monkeypatch.setattr(importer, 'MAX_DOCX_BYTES', 256 * 1024 * 1024)
    monkeypatch.setattr(entry.st, 'file_uploader', lambda *args, **kwargs: None)
    app = AppTest.from_string('''
from app.monthly_report_entry_upload import render_first_upload
render_first_upload(lambda key, default: key, ())
''').run()
    assert not app.exception
    sentence = 'You can review reports up to 256 MiB, but starting reports over 128 MiB cannot be saved.'
    assert any(sentence in caption.value for caption in app.caption)
    assert sentence in starting_upload_options()['help']


def test_starting_picker_uses_lower_configured_review_limit(monkeypatch):
    from app.monthly_report_upload_guidance import starting_report_limit_sentence

    monkeypatch.setattr(importer, 'MAX_DOCX_BYTES', 64 * 1024 * 1024)
    assert starting_report_limit_sentence() == 'Starting reports up to 64 MiB can be reviewed and saved.'


def test_published_inventories_distinguish_review_save_and_processing_budgets():
    from pathlib import Path

    docs = Path(__file__).resolve().parents[1] / 'docs'
    detailed = (docs / 'MONTHLY_STARTING_REPORT_LIMITS.md').read_text()
    routes = (docs / 'MONTHLY_UPLOAD_LIMITS.md').read_text()
    picker = next(line for line in detailed.splitlines() if line.startswith('| Picker identity'))
    package = next(line for line in detailed.splitlines() if line.startswith('| ZIP admission'))
    saved = next(line for line in detailed.splitlines() if line.startswith('| Save original'))
    route = next(line for line in routes.splitlines() if line.startswith('| Starting Report and'))
    assert '256 MiB' in picker
    assert '512 MiB' in package and '128 MiB' in package
    assert all(limit in saved for limit in ('128 MiB', '16 MiB', '256 MiB'))
    assert '256 MiB' in route and '128 MiB' in route


@pytest.mark.parametrize('offset,expected', [
    (-1, 'changed during review'), (0, 'changed during review'), (1, 'exceeds the import limit'),
], ids=['below', 'at', 'above'])
def test_starting_original_save_limit_at_each_boundary(monkeypatch, tmp_path, offset, expected):
    from types import SimpleNamespace
    from app import monthly_report_library as library
    from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles

    profile = synthetic_profiles()[0]
    draft = synthetic_draft(profile, ReportPeriod(2026, 10))
    source = tmp_path / 'synthetic-sparse.docx'
    with source.open('wb') as file:
        file.truncate(128 * 1024 * 1024 + offset)
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setattr(library.hashlib, 'file_digest', lambda *_: SimpleNamespace(hexdigest=lambda: 'a' * 64))
    with pytest.raises(library.LibraryError, match=expected):
        library.save_report_setup(profile, draft, source, {'sha256': 'b' * 64},
                                  assets=(), expected_revision=0, actor='Synthetic reviewer', confirmed=True)
    assert source.stat().st_size == 128 * 1024 * 1024 + offset


def measurements(path):
    with ZipFile(path) as archive:
        members = archive.infolist()
        xml = [item for item in members if item.filename.endswith(('.xml', '.rels'))]
        return {
            'MAX_DOCX_BYTES': path.stat().st_size,
            'MAX_EXPANDED_BYTES': sum(item.file_size for item in members),
            'MAX_MEMBER_BYTES': max(item.file_size for item in members),
            'MAX_XML_BYTES': max(item.file_size for item in xml),
            'MAX_XML_TOTAL': sum(item.file_size for item in xml),
            'MAX_ITEMS': 4,
            'MAX_TEXT': sum(map(len, ('Synthetic Monthly Report', 'Activity Summary',
                                      'Synthetic inspection text', 'Asset', 'Status', 'Pump', 'Ready'))),
            'MAX_CELLS': 4,
        }


@pytest.mark.parametrize('name', ['MAX_DOCX_BYTES', 'MAX_EXPANDED_BYTES', 'MAX_MEMBER_BYTES',
                                   'MAX_XML_BYTES', 'MAX_XML_TOTAL', 'MAX_ITEMS', 'MAX_TEXT', 'MAX_CELLS'])
@pytest.mark.parametrize('allowance,accepted', [(1, True), (0, True), (-1, False)],
                         ids=['below', 'at', 'above'])
def test_package_and_review_budgets_at_each_boundary(report, monkeypatch, name, allowance, accepted):
    before = digest(report)
    monkeypatch.setattr(importer, name, measurements(report)[name] + allowance)
    if accepted:
        inspection = importer.inspect_docx(report)
        assert [item.kind for item in inspection.items] == ['text', 'text', 'text', 'table']
        assert inspection.items[-1].rows == (('Asset', 'Status'), ('Pump', 'Ready'))
    else:
        with pytest.raises(importer.ImportError, match='limit|budget'):
            importer.inspect_docx(report)
    assert digest(report) == before


@pytest.mark.parametrize('allowance,accepted', [(1, True), (0, True), (-1, False)],
                         ids=['below', 'at', 'above'])
def test_first_picker_reports_expansion_boundary_without_changing_original(
        report, monkeypatch, tmp_path, allowance, accepted):
    original = report.read_bytes()
    upload = BytesIO(original)
    upload.name, upload.size = report.name, len(original)
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setattr(importer, 'MAX_EXPANDED_BYTES', measurements(report)['MAX_EXPANDED_BYTES'] + allowance)
    monkeypatch.setattr(entry.st, 'file_uploader', lambda *args, **kwargs: upload)
    monkeypatch.setattr(entry, 'inferred_contracts', lambda inspection, contracts: ())
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_entry_upload import render_first_upload
upload, stage, contracts = render_first_upload(lambda key, value: key, ())
st.session_state['stage_result'] = stage[2].sha256 if stage else ''
''', default_timeout=30).run()
    assert not app.exception
    if accepted:
        assert app.session_state['stage_result'] == digest(report)
        assert not app.warning
    else:
        assert not app.session_state['stage_result']
        assert any(report.name in warning.value and 'expand' in warning.value.lower()
                   for warning in app.warning), [warning.value for warning in app.warning]
        assert any(button.label == 'Retry report analysis' for button in app.button)
    assert report.read_bytes() == original


@pytest.mark.parametrize('allowance,accepted', [(1, True), (0, True), (-1, False)],
                         ids=['below', 'at', 'above'])
def test_selected_normalized_image_budget_at_each_boundary(tmp_path, monkeypatch, allowance, accepted):
    image = BytesIO()
    Image.new('RGB', (12, 12), 'navy').save(image, 'PNG')
    image.seek(0)
    document = Document()
    document.add_heading('Synthetic Monthly Report', 0)
    document.add_picture(image)
    path = tmp_path / 'synthetic-image-reference.docx'
    document.save(path)
    before = digest(path)
    inspection = importer.inspect_docx(path)
    picture = next(item for item in inspection.items if item.kind == 'image')
    mapping = (importer.ImportMapping(picture.id, 'improvements'),)
    normal = importer.map_items(path, inspection, mapping)
    assert len(normal.assets) == 1
    size = len(normal.assets[0][1])
    monkeypatch.setattr(importer, 'MAX_NORMALIZED_BYTES', size + allowance)
    if accepted:
        assert importer.map_items(path, inspection, mapping).assets == normal.assets
    else:
        with pytest.raises(importer.ImportError, match='normalized images'):
            importer.map_items(path, inspection, mapping)
    assert digest(path) == before


@pytest.mark.parametrize('parts,accepted', [(3999, True), (4000, True), (4001, False)],
                         ids=['below', 'at', 'above'])
def test_package_part_count_at_each_boundary(tmp_path, parts, accepted):
    path = tmp_path / 'synthetic-parts.docx'
    with ZipFile(path, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', '<Types/>')
        archive.writestr('word/document.xml',
                         '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                         '<w:body/></w:document>')
        for index in range(parts - 2):
            archive.writestr(f'extras/synthetic-{index:04}.bin', b'x')
    before = digest(path)
    if accepted:
        assert importer.inspect_docx(path).sha256 == before
    else:
        with pytest.raises(importer.ImportError, match='too many'):
            importer.inspect_docx(path)
    assert digest(path) == before


@pytest.mark.parametrize('allowance,accepted', [(1, True), (0, True), (-1, False)],
                         ids=['below', 'at', 'above'])
def test_imported_picture_pixel_budget_at_each_boundary(tmp_path, monkeypatch, allowance, accepted):
    from app import monthly_report_docx as renderer

    image = BytesIO()
    Image.new('RGB', (12, 12), 'navy').save(image, 'PNG')
    image.seek(0)
    document = Document()
    document.add_picture(image)
    path = tmp_path / 'synthetic-pixel-reference.docx'
    document.save(path)
    before = digest(path)
    inspection = importer.inspect_docx(path)
    picture = next(item for item in inspection.items if item.kind == 'image')
    monkeypatch.setattr(renderer, '_MAX_PIXELS_PER_FRAME', 12 * 12 + allowance)
    mapping = (importer.ImportMapping(picture.id, 'improvements'),)
    if accepted:
        assert len(importer.map_items(path, inspection, mapping).assets) == 1
    else:
        with pytest.raises(ValueError, match='too large to decode'):
            importer.map_items(path, inspection, mapping)
    assert digest(path) == before


@pytest.mark.parametrize('allowance,accepted', [(-1, True), (0, True), (1, False)],
                         ids=['below', 'at', 'above'])
def test_imported_picture_member_budget_at_each_boundary(tmp_path, allowance, accepted):
    image = BytesIO()
    Image.new('RGB', (2, 2), 'navy').save(image, 'PNG')
    original_image = image.getvalue()
    image.seek(0)
    document = Document()
    document.add_picture(image)
    template = BytesIO()
    document.save(template)
    path = tmp_path / 'synthetic-image-size-reference.docx'
    size = 30 * 1024 * 1024 + allowance
    with ZipFile(BytesIO(template.getvalue())) as source, ZipFile(path, 'w', ZIP_DEFLATED) as target:
        for info in source.infolist():
            data = (original_image + bytes(size - len(original_image))
                    if info.filename.startswith('word/media/') else source.read(info))
            target.writestr(info, data)
    before = digest(path)
    inspection = importer.inspect_docx(path)
    picture = next(item for item in inspection.items if item.kind == 'image')
    mapping = (importer.ImportMapping(picture.id, 'improvements'),)
    if accepted:
        assert len(importer.map_items(path, inspection, mapping).assets) == 1
    else:
        with pytest.raises(importer.ImportError, match='image exceeds 30 MB'):
            importer.map_items(path, inspection, mapping)
    assert digest(path) == before


@pytest.mark.parametrize('depth,accepted', [(99, True), (100, True), (101, False)],
                         ids=['below', 'at', 'above'])
def test_inspection_xml_depth_at_each_boundary(tmp_path, depth, accepted):
    path = tmp_path / 'synthetic-depth.docx'
    body = '<node>' * (depth - 2) + '</node>' * (depth - 2)
    with ZipFile(path, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', '<Types/>')
        archive.writestr('word/document.xml',
                         '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                         '<w:body>' + body + '</w:body></w:document>')
    before = digest(path)
    if accepted:
        assert importer.inspect_docx(path).sha256 == before
    else:
        with pytest.raises(importer.ImportError, match='complexity'):
            importer.inspect_docx(path)
    assert digest(path) == before


@pytest.mark.parametrize('nodes,accepted', [(999_999, True), (1_000_000, True), (1_000_001, False)],
                         ids=['below', 'at', 'above'])
def test_inspection_xml_node_count_at_each_boundary(tmp_path, nodes, accepted):
    path = tmp_path / 'synthetic-nodes.docx'
    # document, body and container each contribute one start event.
    xml = (b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           b'<w:body><container>' + b'<n/>' * (nodes - 3) + b'</container></w:body></w:document>')
    with ZipFile(path, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', '<Types/>')
        archive.writestr('word/document.xml', xml)
    before = digest(path)
    if accepted:
        assert importer.inspect_docx(path).sha256 == before
    else:
        with pytest.raises(importer.ImportError, match='complexity'):
            importer.inspect_docx(path)
    assert digest(path) == before


@pytest.mark.parametrize('allowance,accepted', [(1, True), (0, True), (-1, False)],
                         ids=['below', 'at', 'above'])
def test_staging_counts_actual_upload_bytes_at_each_boundary(report, monkeypatch, tmp_path, allowance, accepted):
    from app import monthly_report_import_ui as import_ui

    before = digest(report)
    raw = report.read_bytes()
    upload = BytesIO(raw)
    upload.size = 1  # Deliberately understated metadata must not bypass the bound.
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setattr(import_ui, 'MAX_DOCX_BYTES', len(raw) + allowance)
    if accepted:
        temporary, path, inspection = import_ui._stage(upload)
        try:
            assert inspection.sha256 == before and digest(path) == before
        finally:
            temporary.cleanup()
    else:
        with pytest.raises(ValueError, match='import limit'):
            import_ui._stage(upload)
        imports = tmp_path / 'runtime' / 'monthly_reports' / 'imports'
        assert not imports.exists() or not tuple(imports.iterdir())
    assert upload.tell() == 0 and digest(report) == before


@pytest.mark.parametrize('name', ['MAX_VIEW_EXPANDED_BYTES', 'MAX_VIEW_XML_BYTES',
                                   'MAX_VIEW_MEDIA_BYTES', 'MAX_VIEW_XML_NODES',
                                   'MAX_VIEW_PARTS', 'MAX_VIEW_XML_DEPTH'])
@pytest.mark.parametrize('allowance,accepted', [(1, True), (0, True), (-1, False)],
                         ids=['below', 'at', 'above'])
def test_artwork_view_package_budgets_at_each_boundary(tmp_path, monkeypatch, name, allowance, accepted):
    from app import monthly_report_compatibility_view as view

    path = tmp_path / 'synthetic-view-budget.docx'
    document = b'<document><body><container><node/></container></body></document>'
    content_types = b'<Types/>'
    media = b'synthetic media bytes'
    with ZipFile(path, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', content_types)
        archive.writestr('word/document.xml', document)
        archive.writestr('word/media/synthetic.bin', media)
    observed = {
        'MAX_VIEW_EXPANDED_BYTES': len(content_types) + len(document) + len(media),
        'MAX_VIEW_XML_BYTES': len(content_types) + len(document),
        'MAX_VIEW_MEDIA_BYTES': len(media),
        'MAX_VIEW_XML_NODES': 5,
        'MAX_VIEW_PARTS': 3,
        'MAX_VIEW_XML_DEPTH': 4,
    }[name]
    before = digest(path)
    monkeypatch.setattr(view, name, observed + allowance)
    with ZipFile(path) as archive:
        if accepted:
            view._view_budget(archive)
        else:
            with pytest.raises(view.CompatibilityBudgetError):
                view._view_budget(archive)
    assert digest(path) == before


@pytest.mark.parametrize('allowance,accepted', [(1, True), (0, True), (-1, False)],
                         ids=['below', 'at', 'above'])
def test_saved_report_metadata_budget_at_each_boundary(monkeypatch, allowance, accepted):
    from app import monthly_report_library as library

    record = {'activity': 'Synthetic report content.'}
    size = len(library._json(record))
    monkeypatch.setattr(library, 'MAX_JSON_BYTES', size + allowance)
    if accepted:
        assert len(library._store_json_bytes(record)) == size
    else:
        with pytest.raises(library.LibraryError, match='metadata exceeds'):
            library._store_json_bytes(record)


def test_compressed_report_metadata_still_enforces_decompressed_limit(monkeypatch):
    from app import monthly_report_library as library

    record = {'schema': 1, 'activity': 'Synthetic report content. ' * 500}
    raw_size = len(library._json(record))
    monkeypatch.setattr(library, 'MAX_JSON_BYTES', 256)
    stored = library._store_json_bytes(record)
    assert stored.startswith(b'\x1f\x8b') and len(stored) <= library.MAX_JSON_BYTES
    assert library._decode_stored_json(stored) == record
    monkeypatch.setattr(library, 'MAX_JSON_DECOMPRESSED_BYTES', raw_size - 1)
    with pytest.raises(library.LibraryError, match='metadata exceeds'):
        library._decode_stored_json(stored)


@pytest.mark.parametrize('allowance,accepted', [(1, True), (0, True), (-1, False)],
                         ids=['below', 'at', 'above'])
def test_compressed_metadata_never_saves_a_record_that_cannot_be_reopened(monkeypatch, allowance, accepted):
    from app import monthly_report_library as library

    record = {'schema': 1, 'activity': 'Synthetic report content. ' * 500}
    size = len(library._json(record))
    monkeypatch.setattr(library, 'MAX_JSON_BYTES', 256)
    monkeypatch.setattr(library, 'MAX_JSON_DECOMPRESSED_BYTES', size + allowance)
    if accepted:
        assert library._decode_stored_json(library._store_json_bytes(record)) == record
    else:
        with pytest.raises(library.LibraryError, match='metadata exceeds'):
            library._store_json_bytes(record)


@pytest.mark.parametrize('allowance,accepted', [(1, True), (0, True), (-1, False)],
                         ids=['below', 'at', 'above'])
def test_saved_asset_budget_at_each_boundary(monkeypatch, allowance, accepted):
    from app import monthly_report_library as library

    image = BytesIO()
    Image.new('RGB', (2, 2), 'navy').save(image, 'PNG')
    raw = image.getvalue()
    monkeypatch.setattr(library, 'MAX_ASSET_BYTES', len(raw) + allowance)
    if accepted:
        assert library.asset_reference(raw, 'png').endswith('.png')
    else:
        with pytest.raises(library.LibraryError, match='bounded normalized'):
            library.asset_reference(raw, 'png')


def test_existing_upload_guide_matches_artwork_source_limit():
    from pathlib import Path
    from app import monthly_report_compatibility_view as view

    text = (Path(__file__).resolve().parents[1] / 'docs' / 'MONTHLY_UPLOAD_LIMITS.md').read_text()
    row = next(line for line in text.splitlines() if line.startswith('| Starting Report artwork interpretation |'))
    assert f'{view.MAX_VIEW_SOURCE_BYTES // (1024 * 1024)} MiB source envelope' in row
