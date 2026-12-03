"""Source labels must round-trip the actual selected source ID."""
from dataclasses import replace

from app.monthly_report_source_choice_labels import source_choice_labels
from app.monthly_report_sources import ingest
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_section_uploads import prepare_section_pages
from app.monthly_report_setup import merge_report_block
from test_monthly_report_sources import pdf_bytes
from test_water_caption_done import loaded_water, current


def test_unique_names_stay_exact_and_input_is_unchanged():
    filenames = {'a': 'Original.pdf', 'b': 'Changed.pdf'}
    assert source_choice_labels(filenames) == filenames
    assert filenames == {'a': 'Original.pdf', 'b': 'Changed.pdf'}
    assert source_choice_labels({}) == {}


def test_duplicate_names_and_prefix_collisions_remain_distinct_and_stable():
    filenames = {'a'*12+'1': 'Water.pdf', 'a'*12+'2': 'Water.pdf',
                 'c': 'Water.pdf · source ' + 'a'*12,
                 'd': 'Water.pdf · source ' + 'a'*12+'1'}
    before = dict(filenames)
    labels = source_choice_labels(filenames)
    assert filenames == before
    assert len(set(labels.values())) == len(labels)
    assert labels['c'] == filenames['c'] and labels['d'] == filenames['d']
    assert labels == source_choice_labels(dict(reversed(list(filenames.items()))))


def test_same_name_selects_exact_source(monkeypatch, tmp_path):
    app = loaded_water(monkeypatch, tmp_path)
    draft = current(app)
    old = draft.sources[0]
    content, _ = ingest(draft.profile, old.filename, pdf_bytes(1))
    source = replace(content.source, client_page_reviews=((1, page_fingerprint(content.source, 1)),))
    content = replace(content, source=source)
    blocks = {block.key: block for block in draft.blocks}
    addition = prepare_section_pages(draft.profile, (content,), 'water_reports', blocks)['water_reports']
    blocks[addition.key] = merge_report_block(blocks[addition.key], addition, None, None)
    draft = replace(draft, blocks=tuple(blocks.values()), sources=(*draft.sources, source))
    prefix = next(k[:-6] for k, v in app.session_state.filtered_state.items()
                  if k.startswith('report_guided_') and k.endswith('_draft') and v == current(app))
    app.session_state[prefix + '_draft'] = draft
    evidence_key = prefix + '_evidence'
    app.session_state[evidence_key] = (*app.session_state[evidence_key], content)
    app.run()
    for identity, expected_pages in ((old.id, 2), (source.id, 1), (old.id, 2)):
        selector, = [widget for widget in app.selectbox
                       if widget.label == 'File to review' and '_section_water_reports_selected' in widget.key]
        assert len(selector.options) == len(set(selector.options))
        selector.set_value(identity).run()
        next(widget for widget in app.button if widget.label == 'Report pages').click().run()
        assert not app.exception
        editor, = [widget for widget in app.selectbox if widget.label == 'Page to review']
        assert identity in editor.key
        assert len(editor.options) == expected_pages
        next(widget for widget in app.button if widget.label == 'Close report pages').click().run()
    assert current(app).sources == draft.sources


def test_short_ids_cannot_collide_with_literal_suffix_filenames():
    filenames = {'a': 'Water.pdf', 'b': 'Water.pdf',
                 'c': 'Water.pdf · source a', 'd': 'Water.pdf · source a ·'}
    labels = source_choice_labels(filenames)
    assert labels['a'] == 'Water.pdf · source a · ·'
    assert len(set(labels.values())) == 4
    assert labels == source_choice_labels(dict(reversed(list(filenames.items()))))


def test_section_file_chooser_selects_exact_duplicate_name(monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest
    from test_monthly_report_section_uploads import APP, reviewed_content
    profile, original = reviewed_content(monkeypatch, tmp_path, pages=2)
    changed, _ = ingest(profile, original.source.filename, pdf_bytes(1))
    app = AppTest.from_string(APP, default_timeout=20).run()
    app.session_state['synthetic_evidence'] = (original, changed)
    app.session_state['synthetic_evidence_section_routes'] = {
        original.source.id: 'vendor_reports', changed.source.id: 'vendor_reports'}
    app.run()
    for source in (original.source, changed.source, original.source):
        selector, = [w for w in app.selectbox if w.label == 'File to review']
        assert len(set(selector.options)) == 2
        selector.set_value(source.id).run()
        assert not app.exception
        editor, = [w for w in app.selectbox if w.label == 'Page to review']
        assert source.id in editor.key
        assert len(editor.options) == len(source.page_texts)
