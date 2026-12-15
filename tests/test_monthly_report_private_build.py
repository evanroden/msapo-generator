from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from contextvars import copy_context
from hashlib import sha256

import pytest

from app import monthly_report_library as library
from app.monthly_report_model import synthetic_profiles
from app.monthly_report_objects import object_path
from app.monthly_report_private_build import current_root, temporary_library
from app.monthly_report_sources import ingest_batch, source_bytes


def files(root):
    return {p.relative_to(root): sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file()}


def test_private_ingest_reuses_normal_parser_without_shared_writes(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[0]
    shared = library._root()
    shared_source = ingest_batch(profile, (('shared.txt', b'shared only'),))[0][0]
    before = files(shared)
    with temporary_library():
        private = current_root()
        assert private != shared and not private.is_relative_to(shared)
        contents, errors = ingest_batch(profile, (('private.csv', b'Item,Value\nPump,3\n'),))
        assert not errors
        source = contents[0].source
        assert contents[0].tables[0].rows == (('Pump', '3'),)
        assert source_bytes(profile, source) == b'Item,Value\nPump,3\n'
        assert source.sha256 == sha256(b'Item,Value\nPump,3\n').hexdigest()
        assert any(str(p).startswith('objects/') for p in files(private))
        with pytest.raises(FileNotFoundError):
            source_bytes(profile, shared_source.source)
        with pytest.raises(ValueError, match='cannot access shared'):
            library._atomic_write(shared / 'manifest.json', b'no')
        assert object_path(shared / (source.sha256 + '.csv')) is None
        assert files(shared) == before
        stale = copy_context()
        with ThreadPoolExecutor() as pool:
            with pytest.raises(ValueError, match='no longer active'):
                pool.submit(stale.run, library._root).result()
    assert not private.exists()
    assert library._root() == shared
    assert files(shared) == before
    with pytest.raises(ValueError, match='no longer active'):
        stale.run(library._root)


def test_private_scratch_is_removed_after_rejection(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    with pytest.raises(RuntimeError, match='operation failed'):
        with temporary_library():
            private = current_root()
            library._atomic_write(private / 'temp.json', b'temporary')
            raise RuntimeError('operation failed')
    assert not private.exists()
    assert not files(tmp_path)


def test_private_review_keeps_preflight_findings_before_site_filter(tmp_path, monkeypatch):
    from dataclasses import replace
    from app import monthly_report_checks as checks, monthly_report_directory as directory
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_model import (BlockSpec, Facility, ReportDraft, ReportPeriod,
                                          ReportProfile, ReportTable, ResolvedBlock, SectionSpec)
    from app.monthly_report_private_build import generate_reviewed, review_prepared

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    north, south = Facility('north', 'North Campus'), Facility('south', 'South Campus')
    profile = ReportProfile('Synthetic contract', 'synthetic', 'Synthetic report', (north,),
                            template=BUILTIN_PREFIX + 'standard')
    sites = tuple(directory.DirectorySite(site.key, site.title, site.aliases) for site in (north, south))
    monkeypatch.setattr(directory, 'load_directory', lambda *args, **kwargs:
                        directory.DirectoryState(profile.contract, 1, sites, 'Reviewer', '2026-09-01T00:00:00Z'))
    monkeypatch.setattr(library, 'list_profiles', lambda contract: ())
    table = ReportTable(('Item', 'Asset'), (('South Campus', ''), ('Mystery Annex', ''), ('1', 'Pump')))
    section = SectionSpec('capital', '9', 'Capital', (BlockSpec('end_of_life', 'table'),))
    draft = ReportDraft(profile, ReportPeriod(2026, 9), 'Reviewer', (section,),
                        (ResolvedBlock('end_of_life', 'Library', extra_tables=(table,)),))
    original_preflight = checks.preflight

    def preflight_with_source_gate(candidate, *args, **kwargs):
        result = list(original_preflight(candidate, *args, **kwargs))
        if any('Mystery Annex' in row for block in candidate.blocks
               for item in block.extra_tables for row in item.rows):
            result.append(checks.ReportCheck('synthetic_scope', 'Resolve the source site', True, 'end_of_life'))
        return tuple(result)

    monkeypatch.setattr(checks, 'preflight', preflight_with_source_gate)
    _, review_checks = review_prepared(draft, ())
    assert any(item.code == 'synthetic_scope' and item.blocking for item in review_checks)
    with pytest.raises(ValueError, match='Resolve the source site'):
        generate_reviewed(draft, ())
    assert draft.blocks[0].extra_tables == (table,)


def test_current_reviewed_uploads_generate_real_pair_no_history(tmp_path, monkeypatch):
    from dataclasses import replace
    from io import BytesIO
    from zipfile import ZipFile
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_model import ReportPeriod, synthetic_draft
    from app.monthly_report_private_build import generate_reviewed, inspect_sources

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    period = ReportPeriod(2026, 9)

    def upload(value):
        result = BytesIO(value)
        result.name = 'same-name.txt'
        return result

    exact = b'The example meter was inspected.'
    shared = library._root()
    (shared / 'fixture').mkdir(parents=True)
    (shared / 'fixture' / 'snapshot.json').write_bytes(b'unchanged')
    before = files(shared)
    inspected, errors, receipts = inspect_sources(profile, (upload(exact),))
    assert not errors and receipts[0][1] == 'accepted'
    reviewed = replace(inspected[0].source, classification='Reference only')
    draft = replace(synthetic_draft(profile, period), prepared_by='Synthetic Operator', sources=(reviewed,))
    with pytest.raises(ValueError, match='differ from the reviewed'):
        generate_reviewed(draft, (upload(exact + b' edited'),))
    with pytest.raises(ValueError, match='differ from the reviewed'):
        altered = replace(draft, sources=(replace(reviewed, page_texts=('Changed evidence',)),))
        generate_reviewed(altered, (upload(exact),))
    assert files(shared) == before
    package = generate_reviewed(draft, (upload(exact),), acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf and package.pdf.startswith(b'%PDF-')
    with ZipFile(BytesIO(package.docx)) as docx:
        assert docx.testzip() is None
    after = files(shared)
    assert {p: after[p] for p in before} == before
    assert all(p.parts[0] == 'render-jobs' and digest == sha256(b'').hexdigest()
               for p, digest in after.items() if p not in before)


def test_real_staged_document_keeps_contacts_not_old_work(tmp_path, monkeypatch):
    from dataclasses import replace
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_import import inspect_docx
    from app.monthly_report_model import ReportPeriod
    from app.monthly_report_private_build import starting_draft
    from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans
    from test_monthly_report_start_import import report_file

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'shared'))
    path = report_file(tmp_path, month='August 2026', activity=('August 2026 pump work completed.',))
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    inspection = inspect_docx(path)
    target = ReportPeriod(2026, 9)
    analysis = analyze_starting_report(inspection, profile, target)
    plans = automatic_section_plans(inspection, analysis)
    previous = ReportPeriod(*analysis.source_period)
    draft, _ = starting_draft(path, inspection, profile, target, 'Synthetic Operator', plans.values(),
                              source_period=previous)
    assert draft.period == target
    assert next(b for b in draft.blocks if b.key == 'contact_matrix').extra_tables[0].rows
    assert not any('pump work' in b.text for b in draft.blocks)
    assert not library._root().exists()
    with path.open('ab') as original:
        original.write(b' changed after review')
    with pytest.raises(ValueError, match='changed'):
        starting_draft(path, inspection, profile, target, 'Synthetic Operator', plans.values(),
                       source_period=previous)


def test_private_attached_source_page_keeps_normal_review_gate(tmp_path, monkeypatch):
    from dataclasses import replace
    from io import BytesIO
    import pymupdf
    from app.monthly_report_content_policy import page_fingerprint
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_model import ReportPeriod, default_sections, synthetic_draft
    from app.monthly_report_private_build import generate_reviewed, inspect_sources

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    period = ReportPeriod(2026, 9)
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((45, 120), 'September 15, 2026: Inspected the primary plant pump.')
        raw = pdf.tobytes()

    def upload():
        result = BytesIO(raw)
        result.name = 'service.pdf'
        return result

    inspected, errors, _ = inspect_sources(profile, (upload(),))
    assert not errors
    source = replace(inspected[0].source, classification='Vendor service',
                     facility=profile.facilities[0].title, service_date='2026-09-15', selected_pages=(1,))
    draft = replace(synthetic_draft(profile, period), prepared_by='Synthetic Operator', sources=(source,))
    destinations = ((source.id, 'vendor_reports', 1),)
    with pytest.raises(ValueError, match='Include each selected destination'):
        generate_reviewed(draft, (upload(),), page_destinations=destinations)
    base = next(sec for sec in default_sections() if any(b.key == 'vendor_reports' for b in sec.blocks))
    slot = next(b for b in base.blocks if b.key == 'vendor_reports')
    draft = replace(draft, sections=tuple(replace(sec, included=True, blocks=(*sec.blocks, slot))
                    if sec.key == base.key else sec for sec in draft.sections))
    with pytest.raises(ValueError, match='Check page 1'):
        generate_reviewed(draft, (upload(),), page_destinations=destinations)
    assert not files(tmp_path)
    source = replace(source, client_page_reviews=((1, page_fingerprint(source, 1)),))
    reviewed = replace(draft, sources=(source,))
    package = generate_reviewed(reviewed, (upload(),), page_destinations=destinations)
    with pymupdf.open(stream=package.pdf, filetype='pdf') as actual:
        assert any(len(page.get_image_info()) for page in actual)
        assert any('service.pdf' in page.get_text() for page in actual)
    assert not any('objects' in p.parts or 'library' in p.parts for p in files(tmp_path))


def test_private_source_site_confirmation_is_bound_to_original_and_scope(tmp_path, monkeypatch):
    from dataclasses import replace
    from io import BytesIO
    import pymupdf
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_model import ReportDraft, ReportPeriod, ResolvedBlock, default_sections
    from app.monthly_report_private_build import inspect_sources, review_prepared
    from app.monthly_report_source_scope import reviewed_scope
    from app.monthly_report_staged_private_ui import _active_draft

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = replace(synthetic_profiles()[1], template=BUILTIN_PREFIX + 'standard')
    period = ReportPeriod(2026, 9)
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((50, 90), 'Synthetic service report. Pump inspected this month.')
        raw = pdf.tobytes()
    def upload():
        item = BytesIO(raw)
        item.name = 'synthetic-service.pdf'
        return item
    extracted, _, _ = inspect_sources(profile, (upload(),))
    original = replace(extracted[0].source, facility='', service_date='2026-09-15')
    evidence = (replace(extracted[0], source=original),)
    activity = next(section for section in default_sections() if section.key == 'activity')
    base = ReportDraft(profile, period, 'Synthetic editor', (activity,),
                       (ResolvedBlock('activity_summary', 'This month', text='Reviewed synthetic activity.'),))
    draft, routes = _active_draft(base, evidence,
        {original.id: ('improvements', (1,), ('north', 'south'))}, '')
    record = reviewed_scope(draft.sources[0], profile)
    assert record and set(record['facilities']) == {'north', 'south'}
    assert reviewed_scope(replace(draft.sources[0], page_texts=('Changed evidence',)), profile) is None
    _, checks = review_prepared(draft, (upload(),), page_destinations=routes)
    assert not any(item.code == 'source_facility' and item.blocking for item in checks)
    foreign = replace(original, facility='Unrelated Hospital')
    with pytest.raises(ValueError, match='outside the selected report'):
        _active_draft(base, (replace(extracted[0], source=foreign),),
                      {foreign.id: ('improvements', (1,), ('north',))}, '')
    assert not any('objects' in path.parts or 'library' in path.parts for path in files(tmp_path))


def test_private_pdf_controls_keep_explicit_site_choice_with_reviewed_pages(monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace
    from app import reference_preview
    from app.monthly_report_model import ReportPeriod, ReportSource, default_sections, synthetic_draft
    from app.monthly_report_source_scope import reviewed_scope
    from app.monthly_report_sources import SourceContent
    from app.monthly_report_staged_private_ui import _active_draft, _review_pdf

    raw = b'synthetic PDF selection bytes'
    digest = sha256(raw).hexdigest()
    profile = synthetic_profiles()[1]
    source = ReportSource(digest, 'synthetic.pdf', digest, '.pdf', facility='',
                          page_texts=('SERVICE REPORT\nSynthetic pump inspected.',))
    evidence = (SourceContent(source),)
    base = replace(synthetic_draft(profile, ReportPeriod(2026, 9)), sections=default_sections())
    state = {'prefix': 'synthetic', 'selections': {}}
    clicked = []
    class Column:
        def __init__(self, first): self.first = first
        def button(self, label, *, disabled, **kwargs):
            clicked.append((label, disabled))
            return self.first and not disabled
    st = SimpleNamespace(selectbox=lambda label, choices, **kwargs: choices[0],
        multiselect=lambda label, options, **kwargs: ('north', 'south'),
        text_input=lambda *args, **kwargs: '1', columns=lambda n: (Column(True), Column(False)),
        caption=lambda *args: None, warning=lambda *args: None)
    monkeypatch.setattr(reference_preview, 'render_reference', lambda **kwargs: None)
    upload = SimpleNamespace(name='synthetic.pdf', getvalue=lambda: raw)
    _review_pdf(st, state, base, evidence, (upload,))
    assert clicked[0] == ('Use these reviewed pages', False)
    draft, routes = _active_draft(base, evidence, state['selections'], '')
    assert routes == ((source.id, 'improvements', 1),)
    assert set(reviewed_scope(draft.sources[0], profile)['facilities']) == {'north', 'south'}


def test_retiring_old_staged_scope_preserves_new_private_session():
    from types import SimpleNamespace
    from app.monthly_report_staged_private_ui import _KEY, _retire
    old = {'identity': 'old', 'prefix': 'old', 'owner': 'old'}
    newer = {'identity': 'new', 'prefix': 'new', 'owner': 'new'}
    st = SimpleNamespace(session_state={_KEY: newer, 'new_package': 'kept'})
    _retire(st, old)
    assert st.session_state[_KEY] is newer
    assert st.session_state['new_package'] == 'kept'


def test_private_starting_ui_makes_real_downloads_and_discards_stale_scope(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    def app():
        from dataclasses import replace
        import streamlit as st
        from app.monthly_report_designs import BUILTIN_PREFIX
        from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles
        from app.monthly_report_staged_private_ui import begin, finish, render

        profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
        period = ReportPeriod(2026, 9)
        def seed():
            return replace(synthetic_draft(profile, period), prepared_by='Synthetic Operator'), ()

        begin(st)
        try:
            if not st.checkbox('Leave starting review', key='leave'):
                scope = st.radio('Review scope', ['current-approval', 'new-approval'], key='scope')
                render(st, scope, seed, container_key='synthetic_private_stage')
        finally:
            finish(st)

    at = AppTest.from_function(app, default_timeout=20).run()
    assert not at.exception
    button = lambda text: next(b for b in at.button if b.label == text)
    button('Start a private copy').click().run()
    button('Check this private copy').click().run()
    assert not at.exception
    if any(c.label == 'I checked these warnings' for c in at.checkbox):
        next(c for c in at.checkbox if c.label == 'I checked these warnings').check().run()
    button('Create private Word and PDF').click().run()
    assert not at.exception
    prefix = at.session_state['_monthly_staged_private_active']['prefix']
    package = at.session_state[prefix + '_package']
    assert package.pdf.startswith(b'%PDF-') and package.docx.startswith(b'PK')
    assert len(at.get('download_button')) == 2
    at.radio(key='scope').set_value('new-approval').run()
    assert len(at.get('download_button')) == 0
    assert '_monthly_staged_private_active' not in at.session_state
    assert prefix + '_package' not in at.session_state
    button('Start a private copy').click().run()
    assert at.session_state['_monthly_staged_private_active']['prefix'] != prefix
    # A view that does not render the starting block keeps the session; only a
    # closed gate or identity change retires it.
    at.checkbox(key='leave').check().run()
    assert '_monthly_staged_private_active' in at.session_state
    assert not any('objects' in p.parts or 'library' in p.parts for p in files(tmp_path))


def test_private_intake_verifies_current_bytes_without_reextracting(tmp_path, monkeypatch):
    from dataclasses import replace
    from io import BytesIO
    from app import monthly_report_streamed_upload as streaming
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_model import ReportPeriod, synthetic_draft
    from app.monthly_report_private_build import generate_reviewed, read_reviewed_intake, review_prepared
    from app.monthly_report_staged_private_ui import _selected_pages

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    period = ReportPeriod(2026, 9)
    def upload(raw=b'Inspected the meter.'):
        result = BytesIO(raw)
        result.name = 'service.txt'
        return result
    intake = read_reviewed_intake(profile, (upload(),))
    source = replace(intake.contents[0].source, classification='Reference only')
    draft = replace(synthetic_draft(profile, period), sources=(source,))
    def no_second_parse(*args, **kwargs):
        pytest.fail('exact, already reviewed originals were parsed twice')
    monkeypatch.setattr(streaming, 'ingest_uploaded_selection', no_second_parse)
    fingerprint, checks = review_prepared(draft, (upload(),), intake=intake)
    assert not any(check.blocking for check in checks)
    artifact = generate_reviewed(draft, (upload(),), intake=intake,
                                 expected_fingerprint=fingerprint, acknowledged_fingerprint=fingerprint)
    assert artifact.pdf.startswith(b'%PDF-')
    with pytest.raises(ValueError, match='differ from the reviewed files'):
        review_prepared(draft, (upload(b'Altered evidence'),), intake=intake)
    with pytest.raises(ValueError, match='different report'):
        review_prepared(replace(draft, profile=replace(profile, key='another-report')), (upload(),), intake=intake)
    with pytest.raises(ValueError, match='changed after review'):
        generate_reviewed(replace(draft, prepared_by='Another label'), (upload(),), intake=intake,
                          expected_fingerprint=fingerprint, acknowledged_fingerprint=fingerprint)
    assert _selected_pages('1, 3-5, 4', (1, 3, 4, 5)) == (1, 3, 4, 5)
    with pytest.raises(ValueError, match='Choose only readable'):
        _selected_pages('1-5', (1, 3, 4, 5))


def test_builtin_plans_split_design_from_content_gates(tmp_path):
    from app.monthly_report_private_build import builtin_plans

    photo_item = SimpleNamespace(kind='image', part='word/document.xml', word_section=1, position=1, suggested_slot='cover_photo', text='', note='', image_part='m.jpg', image_width=800, image_height=600, id='photo-item', section='cover', image_role='', image_digest='', drawing_labels=())
    sections = (SimpleNamespace(key='cover', items=(photo_item,)), SimpleNamespace(key='capital', items=()))
    base = {'source_sha256': 'a' * 64, 'questions': None, 'selected': (), 'destinations': {},
            'new_assets': (), 'approved': True, 'automatic': True}
    cover = {**base, 'key': 'cover',
             'questions': ('Other cover artwork has no confirmed photograph or logo role.',),
             'selected': ('photo-item',), 'destinations': {'photo-item': 'cover_photo'},
             'approved': False}
    capital = {**base, 'key': 'capital', 'approved': False,
               'questions': ('Check the reporting month for this work; the cover shows an earlier month.',)}
    inspection = SimpleNamespace(sha256='a' * 64, items=())
    plans = {'cover': cover, 'capital': capital}
    # Native/period gates still block unrelated sections.
    assert builtin_plans(sections, plans, inspection, 'same') is None
    plans['capital'] = {**capital, 'approved': True, 'questions': ()}
    adapted = builtin_plans(sections, plans, inspection, 'same')
    assert adapted is not None
    private_cover = next(p for p in adapted if p['key'] == 'cover')
    assert private_cover['selected'] == ('photo-item',)
    assert private_cover['approved'] and not private_cover['questions']
    # A photo that was never chosen still blocks the private path.
    plans['cover'] = {**cover, 'selected': (), 'destinations': {}}
    plans['cover'] = {**cover, 'selected': (), 'destinations': {}, 'cover_photo_omitted': True, 'cover_photo_source_ids': ('photo-item',)}
    assert builtin_plans(sections, plans, inspection, 'same') is not None
    plans['cover'] = {**cover, 'selected': (), 'destinations': {}}
    assert builtin_plans(sections, plans, inspection, 'same') is None


def test_private_site_scope_choice_feeds_output_gate(tmp_path, monkeypatch):
    from dataclasses import replace
    from io import BytesIO
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_model import ReportPeriod, synthetic_draft
    from app.monthly_report_private_build import inspect_sources
    from app.monthly_report_staged_private_ui import _active_draft

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    period = ReportPeriod(2026, 9)
    def upload():
        result = BytesIO(b'Inspected the plant system.')
        result.name = 'unlabeled.txt'
        return result
    evidence, _, _ = inspect_sources(profile, (upload(),))
    assert evidence[0].source.facility == ''
    base = replace(synthetic_draft(profile, period), prepared_by='Synthetic Operator')
    draft, routes = _active_draft(base, evidence, {}, '', {})
    assert draft.sources[0].classification == 'Reference only'
    site = profile.facilities[0].title
    draft, routes = _active_draft(base, evidence, {}, '', {evidence[0].source.id: site})
    assert draft.sources[0].facility == site
    draft, routes = _active_draft(base, evidence, {}, '', {evidence[0].source.id: 'reference'})
    assert draft.sources[0].classification == 'Reference only' and draft.sources[0].facility == ''


def test_private_reference_override_drops_previously_reviewed_pages(tmp_path, monkeypatch):
    from dataclasses import replace
    from io import BytesIO
    from zipfile import ZipFile
    import pymupdf
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_model import ReportPeriod, default_sections, synthetic_draft
    from app.monthly_report_private_build import generate_reviewed, read_reviewed_intake, review_prepared
    from app.monthly_report_staged_private_ui import _active_draft

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((40, 90), 'September 15, 2026: Invented exclusion marker for a pump inspection.')
        raw = pdf.tobytes()

    def upload():
        result = BytesIO(raw)
        result.name = 'excluded-synthetic.pdf'
        return result

    intake = read_reviewed_intake(profile, (upload(),))
    source = intake.contents[0].source
    assert not source.facility
    base = synthetic_draft(profile, ReportPeriod(2026, 9))
    site = profile.facilities[0].title
    slot = next(b for s in default_sections() for b in s.blocks if b.key == 'improvements')
    base = replace(base, sections=(replace(base.sections[0], blocks=(*base.sections[0].blocks, slot)),
                                  *base.sections[1:]))
    selections = {source.id: ('improvements', (1,))}
    chosen, stale_routes = _active_draft(base, intake.contents, selections, '', {source.id: site})
    assert chosen.sources[0].selected_pages == (1,) and stale_routes
    assert chosen.sources[0].client_page_reviews

    for scope in ({source.id: 'reference'}, {}):
        draft, routes = _active_draft(base, intake.contents, selections.copy(), '', scope)
        assert routes == () and draft.sources[0].classification == 'Reference only'
        assert not draft.sources[0].selected_pages and not draft.sources[0].client_page_reviews
        with pytest.raises(ValueError, match='no longer selected'):
            generate_reviewed(draft, (upload(),), page_destinations=stale_routes, intake=intake)
        fp, checks = review_prepared(draft, (upload(),), intake=intake)
        assert not any(check.blocking for check in checks)
        package = generate_reviewed(draft, (upload(),), intake=intake, expected_fingerprint=fp,
                                    acknowledged_fingerprint=fp)
        with ZipFile(BytesIO(package.docx)) as word:
            xml = word.read('word/document.xml')
            assert b'excluded-synthetic.pdf' not in xml and b'Invented exclusion marker' not in xml
            assert not any(name.startswith('word/media/') for name in word.namelist())
        with pymupdf.open(stream=package.pdf, filetype='pdf') as final:
            assert not any('excluded-synthetic.pdf' in p.get_text() or 'Invented exclusion marker' in p.get_text()
                           or p.get_image_info() for p in final)
    _active_draft(base, intake.contents, selections, '', {source.id: 'reference'})
    assert not selections
