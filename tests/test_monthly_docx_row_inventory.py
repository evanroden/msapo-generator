"""Word row coverage is source-bound evidence, not report approval."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO

from docx import Document
from docx.oxml import OxmlElement
import pytest

from app import monthly_report_library as library, monthly_report_sources as sources
from app.monthly_report_extraction_coverage import exclude_from_coverage, source_coverage
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles
from app.monthly_report_source_manifest import source_manifest


def _document(value='Inspect the pump'):
    document = Document()
    document.add_paragraph('Synthetic source introduction.')
    table = document.add_table(rows=4, cols=2)
    for row, values in zip(table.rows, (
            ('Role', 'Finding'), ('Engineer', value),
            ('Role', 'Finding'), ('Operator', 'Follow up\nwithout inventing closure'))):
        for cell, text in zip(row.cells, values):
            cell.text = text
    for row in (table.rows[0], table.rows[2]):
        row._tr.get_or_add_trPr().append(OxmlElement('w:tblHeader'))
    raw = BytesIO()
    document.save(raw)
    return raw.getvalue()


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    return synthetic_profiles()[0]


def _draft(profile, content):
    return replace(synthetic_draft(profile, ReportPeriod(2026, 9)),
                   sources=(content.source,))


def test_docx_rows_have_original_item_coordinates_and_never_auto_approve(profile):
    raw = _document()
    content, _ = sources.ingest(profile, 'synthetic.docx', raw)
    table, = content.docx_tables
    assert content.source.sha256 == sha256(raw).hexdigest()
    assert len(table.row_digests) == 4
    assert len(set(table.row_digests)) == 4  # repeated headers are separate occurrences
    assert table.row_roles[2] == 'repeated_header'
    assert table.part == 'word/document.xml' and table.position > 0
    assert sources.source_bytes(profile, content.source) == raw
    draft = _draft(profile, content)
    ledger = source_coverage(draft, content.source, content)
    row_items = [item for item in ledger.items if item.item_id.startswith('word:') and item.kind == 'row']
    assert len(row_items) == 4 and ledger.tables == 1 and ledger.rows == 4
    assert [item.state for item in row_items] == ['review', 'review', 'excluded', 'review']
    assert all(item.page == table.item_number for item in row_items)
    manifest = source_manifest(draft, content.source, content)
    manifest_rows = [item for item in manifest.items if item.key.startswith('word:') and item.kind == 'row']
    assert len(manifest_rows) == 4
    assert [item.status for item in manifest_rows] == ['included', 'included', 'not_relevant', 'included']
    assert all(item.page == table.item_number for item in manifest_rows)
    assert not any(item.status == 'extracted' for item in manifest_rows)


def test_docx_inventory_cache_is_reused_and_foreign_or_changed_data_is_not(profile, monkeypatch):
    raw = _document()
    first, _ = sources.ingest(profile, 'synthetic.docx', raw)
    with monkeypatch.context() as patch:
        patch.setattr(sources, 'inspect_docx', lambda *_: pytest.fail('unchanged Word file was parsed again'))
        again, _ = sources.ingest(profile, 'renamed.docx', raw)
    assert again.docx_tables == first.docx_tables
    changed, _ = sources.ingest(profile, 'synthetic.docx', _document('Different finding'))
    assert changed.source.sha256 != first.source.sha256
    assert changed.docx_tables[0].row_digests[1] != first.docx_tables[0].row_digests[1]
    draft = _draft(profile, first)
    stale = source_coverage(draft, first.source, changed)
    assert any(item.item_id == 'source:stale-extraction' and item.state == 'blocked' for item in stale.items)
    assert not any(item.item_id.startswith('word:') for item in stale.items)
    unavailable = source_coverage(draft, first.source, None)
    assert unavailable.tables is None and unavailable.rows is None
    assert any(item.item_id == 'tables:unavailable' for item in unavailable.items)


def test_interrupted_word_parse_recovers_inventory_without_reparsing(profile, monkeypatch):
    raw = _document()
    with monkeypatch.context() as patch:
        patch.setattr(sources, 'suggest_facts', lambda *_, **__: (_ for _ in ()).throw(RuntimeError('interrupted')))
        with pytest.raises(RuntimeError, match='interrupted'):
            sources.ingest(profile, 'synthetic.docx', raw)
    with monkeypatch.context() as patch:
        patch.setattr(sources, 'inspect_docx', lambda *_: pytest.fail('completed Word parse was repeated'))
        resumed, _ = sources.ingest(profile, 'synthetic.docx', raw)
    assert len(resumed.docx_tables) == 1 and len(resumed.docx_tables[0].row_digests) == 4


def test_invalid_inventory_cache_is_reparsed_from_the_unchanged_original(profile):
    raw = _document()
    first, _ = sources.ingest(profile, 'synthetic.docx', raw)
    cache = sources._path(profile, first.source.sha256, '.json')
    saved = library._read(cache)
    saved['docx_tables'][0]['row_digests'][1] = 'not-a-digest'
    library._atomic_write(cache, library._store_json_bytes(saved))
    repaired, _ = sources.ingest(profile, 'synthetic.docx', raw)
    assert repaired.docx_tables == first.docx_tables
    assert sources.source_bytes(profile, repaired.source) == raw


def test_collapsed_coverage_counts_match_detailed_rows_and_exclusions(profile):
    content, _ = sources.ingest(profile, 'synthetic.docx', _document())
    draft = _draft(profile, content)
    item = next(item for item in source_coverage(draft, content.source, content).items
                if item.item_id.startswith('word:') and item.state == 'review')
    draft = exclude_from_coverage(draft, item, 'This older item is not relevant.', content=content)
    detailed = source_coverage(draft, content.source, content)
    collapsed = source_coverage(draft, content.source, content, include_word_rows=False)
    assert (collapsed.needs_review, collapsed.excluded, collapsed.applied, collapsed.limited) == (
        detailed.needs_review, detailed.excluded, detailed.applied, detailed.limited)
    assert not any(item.item_id.startswith('word:') and item.kind == 'row' for item in collapsed.items)


def test_large_inventory_keeps_all_rows_accessible_in_pages(profile):
    from streamlit.testing.v1 import AppTest
    from app.monthly_report_sources import DocxTableInventory

    content, _ = sources.ingest(profile, 'synthetic.docx', _document())
    table, = content.docx_tables
    table = replace(table, row_digests=tuple(sha256(str(n).encode()).hexdigest() for n in range(205)),
                    row_roles=('data',) * 205)
    content = replace(content, docx_tables=(table,))
    draft = _draft(profile, content)
    collapsed = source_coverage(draft, content.source, content, include_word_rows=False)
    assert collapsed.deferred_review == 205
    assert not any(item.item_id.startswith('word:') for item in collapsed.items)

    def app():
        import streamlit as st
        from app.monthly_report_coverage_ui import render_coverage
        draft, content = st.session_state['draft'], st.session_state['content']
        render_coverage(draft, (content,), 'synthetic', {b.key: b for b in draft.blocks})

    at = AppTest.from_function(app)
    at.session_state['draft'], at.session_state['content'] = draft, content
    at.run()
    next(button for button in at.button if button.label == 'Review extraction coverage').click().run()
    assert not at.exception
    pages = next(item for item in at.selectbox if item.label == 'Coverage page')
    assert len(pages.options) >= 3
    pages.set_value(2).run()
    assert not at.exception
    items = next(item for item in at.selectbox if item.label == 'Source item needing review')
    assert any('row:205' in option for option in items.options)
