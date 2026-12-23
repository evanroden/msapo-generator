"""Invented incident packet; no uploaded report or real client identifiers."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
import os
import re
import shutil
import subprocess

from docx import Document
from PIL import Image, ImageDraw
import pymupdf
import pytest

from app import monthly_report_sources as sources
from app.monthly_report_docx import generate_report
from app.monthly_report_model import BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, SectionSpec, synthetic_profiles
from app.monthly_report_preview import preview_report, preview_section
from app.monthly_report_structured_uploads import native_update, reader_sources
from app.monthly_report_vendor_excerpt import reviewed_excerpt_candidates
from tests.conftest import requires_libreoffice

PROFILE = synthetic_profiles()[0]
PERIOD = ReportPeriod(2026, 11)
SAFE = 'Findings: The synthetic feed pump stalled on November 12. The operator checked the inlet. Restart status was not recorded.'
PRIVATE, DISPUTE, PRICE, STALE = 'Privatesable', 'Disputefalcon', 'Pricingquartz', 'Stalemoose'
PIXEL = (206, 13, 190)


def packet(monkeypatch, tmp_path, *, event=SAFE, profile=PROFILE, service_day="2026-11-12"):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    image = Image.new('RGB', (200, 60), PIXEL)
    ImageDraw.Draw(image).text((10, 15), 'PRIVATE CANARY', fill='white')
    raw_image = BytesIO()
    image.save(raw_image, format='PNG')
    with pymupdf.open() as pdf:
        for day, title, lines in (
                (service_day, 'Equipment Incident Technical Record', (event.rsplit(". ", 1)[0] + ".", event.rsplit(". ", 1)[1])),
                (service_day, 'Internal only equipment incident dispute', (
                    f'Findings: Inspected feed pump for {PRIVATE}.', f'Dispute: {DISPUTE} remains private.')),
                (service_day, 'Incident pricing addendum', (f'Pricing: {PRICE} $12,543.00.',)),
                ('2026-10-30', 'Equipment Incident Technical Record', (
                    f'Findings: Inspected synthetic pump for {STALE}.',))):
            page = pdf.new_page()
            for i, line in enumerate((title, f'Service date: {day}',
                                     f'Facility: {profile.facilities[0].title}')):
                page.insert_text((40, 45 + 18 * i), line, fontsize=10)
            page.insert_text((40, 125), '\n'.join(lines), fontsize=10)
            if title.startswith('Internal'):
                page.insert_image(pymupdf.Rect(40, 165, 240, 225), stream=raw_image.getvalue())
                page.insert_link({'kind': pymupdf.LINK_URI, 'from': pymupdf.Rect(40, 163, 240, 227),
                                  'uri': 'https://private.example.invalid/' + PRIVATE})
        pdf.embfile_add('private.txt', PRIVATE.encode())
        raw = pdf.tobytes()
    ingested, _ = sources.ingest(profile, 'synthetic-incident-record.pdf', raw)
    source = replace(ingested.source, classification='Reference only', service_date=service_day,
                     facility=profile.facilities[0].title, selected_pages=())
    return replace(ingested, source=source), raw


def draft_for(source, excerpt=None):
    spec = SectionSpec('activity', '2', 'Monthly Activity', (BlockSpec('activity_summary', 'rich_text'),))
    return ReportDraft(PROFILE, PERIOD, 'Synthetic Reviewer', (spec,),
                       (excerpt or ResolvedBlock('activity_summary', 'This month', text=SAFE),), sources=(source,))


def text_norm(text):
    return re.sub(r'\s+', ' ', text).strip()


def assert_pdf(raw, label):
    assert raw, label
    with pymupdf.open(stream=raw, filetype='pdf') as pdf:
        assert pdf.embfile_count() == 0
        pages = []
        for page in pdf:
            assert not any(link.get('kind') == pymupdf.LINK_URI for link in page.get_links())
            pixels = page.get_pixmap(matrix=pymupdf.Matrix(2 if label == 'full' else 1.2,
                                                            2 if label == 'full' else 1.2), alpha=False)
            rgb = Image.frombytes('RGB', (pixels.width, pixels.height), pixels.samples)
            # Raster canary can be absent from the text layer even when visible.
            import numpy as np
            cols = np.asarray(rgb)
            assert not ((cols[:,:,0] > 175) & (cols[:,:,1] < 45) & (cols[:,:,2] > 155)).any()
            page_text = page.get_text()
            if label == 'full':
                assert shutil.which('tesseract'), 'Full preview requires raster verification'
                page_text = subprocess.run(['tesseract', 'stdin', 'stdout', '--psm', '6'],
                    input=pixels.tobytes('png'), capture_output=True, check=True, timeout=30).stdout.decode()
            pages.append(page_text)
            folder = os.environ.get('MSAPO_INCIDENT_EVIDENCE_DIR')
            if folder and 'synthetic feed pump' in page_text:
                rgb.save(Path(folder) / (label + '.png'))
        all_text = text_norm(' '.join(pages))
        assert all_text.count(SAFE) == 1, (label, all_text)
        assert all(term.casefold() not in all_text.casefold() for term in (PRIVATE, DISPUTE, PRICE, STALE, '12,543'))


def test_reference_packet_not_auto_copied(monkeypatch, tmp_path):
    content, raw = packet(monkeypatch, tmp_path)
    auto = native_update((content,), 'activity_summary')
    assert not auto.text and not auto.references
    assert not reader_sources((content,), 'activity_summary')
    from app.monthly_report_content_policy import page_fingerprint
    from app.monthly_report_financial_policy import financial_output_gate
    source = content.source
    reviewed = replace(source, selected_pages=(1, 2, 3, 4), client_page_reviews=tuple(
        (page, page_fingerprint(source, page)) for page in (1, 2, 3, 4)))
    for page in (1, 2, 3, 4):
        assert not financial_output_gate(source=reviewed, page=page, profile=PROFILE,
                                         destination='improvements').allowed
    assert sources.source_bytes(PROFILE, content.source) == raw


def test_reference_packet_has_one_explicit_scoped_proposal(monkeypatch, tmp_path):
    content, _ = packet(monkeypatch, tmp_path)
    proposal, = reviewed_excerpt_candidates(content.source, PROFILE, PERIOD)
    assert proposal.page == 1 and proposal.text == SAFE
    assert proposal.source_fingerprint == content.source.fingerprint


@requires_libreoffice
def test_manual_control_keeps_packet_out_of_all_outputs(monkeypatch, tmp_path):
    content, raw = packet(monkeypatch, tmp_path)
    draft = draft_for(content.source)
    # Hand-written control only. This does not establish source-bound intake.
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf, package.pdf_error
    with ZipFile(BytesIO(package.docx)) as docx:
        assert not any(name.startswith(('word/media/', 'word/embeddings/')) for name in docx.namelist())
        for name in docx.namelist():
            if name.endswith(('.xml', '.rels')):
                assert not any(term.encode() in docx.read(name) for term in (PRIVATE, DISPUTE, PRICE, STALE, '12,543'))
    assert sum(p.text == SAFE for p in Document(BytesIO(package.docx)).paragraphs) == 1
    for label, output in (('section', preview_section(draft, 'activity').pdf),
                          ('full', preview_report(draft).pdf), ('export', package.pdf)):
        assert_pdf(output, label)
    assert sha256(sources.source_bytes(PROFILE, content.source)).digest() == sha256(raw).digest()


def accept_from_editor(content):
    from streamlit.testing.v1 import AppTest
    from tests.test_vendor_payment_technical_excerpt import APP, click
    existing = ResolvedBlock('activity_summary', 'This month', text='Synthetic editor note.')
    app = AppTest.from_string(APP, default_timeout=30)
    app.session_state.draft = draft_for(content.source, existing)
    app.session_state.content = content
    app.run()
    click(app, 'Find technical passages')
    assert [item.value for item in app.text] == [SAFE]
    assert next(item for item in app.button if item.label == 'Add reviewed passage to Activity').disabled
    app.checkbox[0].check().run()
    click(app, 'Add reviewed passage to Activity')
    draft = app.session_state.draft
    assert draft.blocks[0].text == existing.text + '\n\n' + SAFE
    assert draft.blocks[0].references and not draft.blocks[0].asset_hashes
    assert draft.sources == (content.source,) and not draft.sources[0].selected_pages
    return draft


@requires_libreoffice
def test_explicit_acceptance_and_stale_source_gate_in_every_output(monkeypatch, tmp_path):
    content, raw = packet(monkeypatch, tmp_path)
    draft = accept_from_editor(content)
    block = draft.blocks[0]
    # The paragraph is native editable text, not a raster or an attachment.
    # Preserve an independent human edit during preview/export.
    draft = replace(draft, blocks=(replace(block, text=block.text.replace(
        'Synthetic editor note.', 'Edited synthetic note.')),))
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf, package.pdf_error
    assert [p.text for p in Document(BytesIO(package.docx)).paragraphs].count(SAFE) == 1
    assert any(p.text == 'Edited synthetic note.' for p in Document(BytesIO(package.docx)).paragraphs)
    with ZipFile(BytesIO(package.docx)) as docx:
        assert not any(name.startswith(('word/media/', 'word/embeddings/')) for name in docx.namelist())
        assert not any(term.encode() in docx.read(name) for name in docx.namelist()
                       if name.endswith(('.xml', '.rels')) for term in (PRIVATE, DISPUTE, PRICE, STALE))
    for label, output in (('section', preview_section(draft, 'activity').pdf),
                          ('full', preview_report(draft).pdf), ('export', package.pdf)):
        assert_pdf(output, label)
    for stale in (replace(draft, sources=()), replace(draft, sources=(replace(
            content.source, service_date='2026-10-30'),))):
        for build in (lambda: preview_section(stale, 'activity'), lambda: preview_report(stale),
                      lambda: generate_report(stale, acknowledged_fingerprint=stale.fingerprint)):
            with pytest.raises(ValueError, match='incident passage'):
                build()
    assert sources.source_bytes(PROFILE, content.source) == raw


@pytest.mark.parametrize('when', ['October 12', 'October 12, 2026', '2026-10-12', '10/12/2026', 'yesterday'])
def test_current_service_header_cannot_admit_dated_old_or_unclear_incident(monkeypatch, tmp_path, when):
    content, _ = packet(monkeypatch, tmp_path, event=SAFE.replace('November 12', when))
    assert not reviewed_excerpt_candidates(content.source, PROFILE, PERIOD)


@pytest.mark.parametrize('changed', [True, False])
def test_missing_or_replaced_stored_original_blocks_all_client_outputs(monkeypatch, tmp_path, changed):
    from app.monthly_report_sources import _existing_original_path, _original_candidates
    content, _ = packet(monkeypatch, tmp_path)
    draft = accept_from_editor(content)
    selected = _existing_original_path(PROFILE, content.source.sha256, '.pdf')
    copies = {p for p in _original_candidates(PROFILE, content.source.sha256, '.pdf') if p.exists()}
    assert selected in copies and len(copies) == 2
    for path in copies:
        path.unlink()
        if changed:
            with pymupdf.open() as pdf:
                pdf.new_page().insert_text((40, 40), 'Invented substitute, not the reviewed original')
                pdf.save(path)
    for build in (lambda: preview_section(draft, 'activity'), lambda: preview_report(draft),
                  lambda: generate_report(draft, acknowledged_fingerprint=draft.fingerprint)):
        with pytest.raises(ValueError, match='incident passage'):
            build()


@requires_libreoffice
def test_native_clear_undo_and_explicit_restart_of_incident_review(monkeypatch, tmp_path):
    from app.monthly_report_source_scope import invalid_incident_excerpt
    from streamlit.testing.v1 import AppTest
    from tests.test_vendor_payment_technical_excerpt import APP, click

    content, _ = packet(monkeypatch, tmp_path)
    snippet = """from app.monthly_report_guided import _edit_content
from app.monthly_report_model import BlockSpec
from app.monthly_report_ui import _field
block = blocks['activity_summary']
blocks['activity_summary'] = _edit_content(BlockSpec('activity_summary', 'rich_text'), block, None, 'vendor-test', {}, _field)
st.session_state.draft = replace(draft, blocks=tuple(blocks.values()))"""
    editor = AppTest.from_string(APP.replace('st.session_state.draft = replace(draft, blocks=tuple(blocks.values()))', snippet), default_timeout=30)
    editor.session_state.draft = accept_from_editor(content)
    editor.session_state.content = content
    editor.run()
    accepted = editor.session_state.draft.blocks[0]
    from app.monthly_report_guided import _edited_rich_text
    changed = _edited_rich_text(accepted, accepted.text.replace('not recorded', 'confirmed'))
    unsafe = replace(editor.session_state.draft, blocks=(changed,))
    assert invalid_incident_excerpt(unsafe) == 'activity_summary'
    with pytest.raises(ValueError, match='incident passage'):
        preview_section(unsafe, 'activity')
    click(editor, 'Clear Activity for this report')
    cleared = editor.session_state.draft
    assert not cleared.blocks[0].text and cleared.blocks[0].references == accepted.references
    assert not invalid_incident_excerpt(cleared)
    # Full actual preview remains available. A truly empty targeted section may
    # render no content, but its reason must not be a stale incident receipt.
    assert preview_report(cleared).pdf
    try:
        preview_section(cleared, 'activity')
    except ValueError as error:
        assert 'incident passage' not in str(error)
    click(editor, 'Undo Clear Activity')
    assert editor.session_state.draft.blocks[0].text == accepted.text
    assert editor.session_state.draft.blocks[0].references == accepted.references
    click(editor, 'Clear Activity for this report')
    click(editor, 'Find technical passages')
    editor.checkbox[0].check().run()
    click(editor, 'Add reviewed passage to Activity')
    restarted = editor.session_state.draft
    assert restarted.blocks[0].text == SAFE and len(restarted.blocks[0].references) == 2
    assert not invalid_incident_excerpt(restarted)
    click(editor, 'Clear Activity for this report')
    independent = 'The synthetic operator logged an unrelated door inspection.'
    editor.text_area[0].set_value(independent).run()
    authored = editor.session_state.draft
    assert authored.blocks[0].text == independent and not authored.blocks[0].references
    assert not invalid_incident_excerpt(authored)
    assert preview_report(authored).pdf
    assert preview_section(authored, 'activity').pdf
    package = generate_report(authored, acknowledged_fingerprint=authored.fingerprint)
    assert package.pdf and any(independent == p.text for p in Document(BytesIO(package.docx)).paragraphs)
    assert not any(button.label == 'Undo Clear Activity' for button in editor.button)


@pytest.mark.parametrize('earlier', ['12 October 2026', 'October 2026', '12 Oct.', 'October',
                                     '12.10.2026', '12-10-2026', '10/2026', 'May 2026', 'last month'])
def test_current_followup_never_masks_unresolved_old_date(monkeypatch, tmp_path, earlier):
    event = f'Findings: The synthetic feed pump stalled in {earlier}. The operator checked the inlet on November 12.'
    content, _ = packet(monkeypatch, tmp_path, event=event)
    assert not reviewed_excerpt_candidates(content.source, PROFILE, PERIOD)


@requires_libreoffice
def test_guided_review_retires_cached_downloads_and_ticket_after_source_removed(monkeypatch, tmp_path):
    from app import monthly_report_output_ui as output_ui, reference_preview
    from app.monthly_report_source_scope import contribution_receipt
    from app.monthly_report_sources import _original_candidates
    from test_monthly_report_output_status_ui import _current_output_draft, widget
    from test_monthly_report_ui import monthly

    app = monthly(monkeypatch, tmp_path)
    widget(app, 'text_input', 'Prepared by').set_value('Synthetic Reviewer').run()
    key, draft = _current_output_draft(app)
    body = SAFE.replace('November 12', 'September 12')
    content, _ = packet(monkeypatch, tmp_path, profile=draft.profile,
                        service_day='2026-09-12', event=body)
    source = content.source
    passage, = reviewed_excerpt_candidates(source, draft.profile, draft.period)
    block = next(b for b in draft.blocks if b.key == 'activity_summary')
    receipt = contribution_receipt(passage.reference, draft.profile, draft.period, block.key,
        text=passage.text, source=source, prior_block=block, purpose='incident-excerpt-v1')
    updated = replace(block, source='This month', text=body, references=(passage.reference, receipt))
    app.session_state[key] = replace(draft, sources=(source,),
        blocks=tuple(updated if b.key == block.key else b for b in draft.blocks))
    report_prefix = key.removesuffix('_draft')
    app.session_state[report_prefix + "_evidence"] = (content,)
    discarded = []
    real_discard = output_ui.discard_current_session_pdf_preview
    def track_discard(prefix, scope):
        discarded.append((prefix, scope))
        return real_discard(prefix, scope)
    monkeypatch.setattr(output_ui, 'discard_current_session_pdf_preview', track_discard)
    callbacks = []
    monkeypatch.setattr(reference_preview, 'render_reference', lambda *a, **kw: callbacks.append(kw['is_current']))
    app.run()
    for check in app.checkbox:
        if check.label == 'I checked these specific warnings' and not check.value:
            check.check().run()
            break
    create = widget(app, 'button', 'Create Word and PDF')
    assert not create.disabled, ([item.value for item in app.error], [item.value for item in app.warning])
    create.click().run()
    assert not app.exception
    assert [button.label for button in app.get('download_button')] == ['Download DOCX', 'Download PDF'], (
        [item.value for item in app.error], [item.value for item in app.warning])
    assert callbacks
    removed = [path for path in _original_candidates(draft.profile, source.sha256, '.pdf') if path.exists()]
    assert len(removed) == 2
    for path in removed:
        path.unlink()
    discarded.clear()
    app.run()
    assert not app.exception
    assert not app.get('download_button')
    assert report_prefix + '_package' not in app.session_state
    assert any(prefix == report_prefix for prefix, _ in discarded)
    assert any('downloads were retired' in item.value for item in app.warning)


@pytest.mark.parametrize('body', (
    'The pump originally failed in the previous reporting period.',
    'This is a historical equipment failure.',
    'The pump failed last week.',
    'The pump failed.',
    'The pump and yesterday\'s valve stopped.',
))
def test_dated_response_cannot_supply_the_incident_date(monkeypatch, tmp_path, body):
    event = f'Findings: {body} The operator checked the inlet on November 12.'
    content, _ = packet(monkeypatch, tmp_path, event=event)
    assert not reviewed_excerpt_candidates(content.source, PROFILE, PERIOD)


def test_explicitly_dated_incident_not_free_form_history(monkeypatch, tmp_path):
    body = ('Findings: On November 12, the pump failed. The operator checked the inlet on November 12. '
            'Operational impact was not recorded.')
    content, _ = packet(monkeypatch, tmp_path, event=body)
    proposal, = reviewed_excerpt_candidates(content.source, PROFILE, PERIOD)
    assert proposal.text == body


@requires_libreoffice
@pytest.mark.parametrize('lost', ['original', 'request'])
@pytest.mark.parametrize('legacy', [False, True])
def test_mounted_targeted_fragment_rechecks_actual_bytes_before_cached_raster(monkeypatch, tmp_path, lost, legacy):
    from app import monthly_report_section_preview_ui as ui
    from app.monthly_report_preview_store import STORE
    from app.monthly_report_sources import _original_candidates
    from streamlit.testing.v1 import AppTest

    content, raw = packet(monkeypatch, tmp_path)
    draft = accept_from_editor(content)
    # Render the real native PDF once; the worker boundary below isolates
    # cache accounting from the time needed to convert oversized metadata.
    generated = preview_section(draft, 'activity')
    if not legacy:
        block = replace(draft.blocks[0], text=draft.blocks[0].text + '\n\n' +
                        'Synthetic independent operator note. ' * 9000)
        draft = replace(draft, blocks=(block,))
        assert len(str(draft)) > ui.ORDERED_CACHE_BYTES
    monkeypatch.setattr(ui, 'preview_section', lambda *args, **kwargs: generated)
    app = AppTest.from_string("""
import streamlit as st
from app import monthly_report_section_preview_ui as ui
from app.monthly_report_preview import section_preview_fingerprint
from app.monthly_report_preview_store import STORE
prefix='incident-mounted'
draft=st.session_state.draft
if st.session_state.get('seed'):
    state=ui._ordered_preview_state(prefix)
    fingerprint=section_preview_fingerprint(draft,'activity')
    state['visible']['activity']=True
    ui._register_preview_request(state,'activity',fingerprint,draft,{},'Activity')
    scoped=state['requests']['activity'][1]
    entry=ui._build_preview_entry(scoped,'activity',{},'Activity',state['owner'],release_slot=False)
    if st.session_state.legacy:
        entry.pop('requires_incident_originals', None)
        entry['incident_source_scope']=scoped
    state['cache']['activity']={'fingerprint':fingerprint,**entry}
    st.session_state.owner=state['owner']
    st.session_state.ticket=entry['ticket']
    ui._bound_ordered_preview_cache(state)
elif st.session_state.get('drop_request'):
    ui._ordered_preview_state(prefix)['requests'].pop('activity',None)
ui._render_ordered_preview('activity',prefix,'Activity')
""", default_timeout=30)
    seen = []
    monkeypatch.setattr(ui, 'render_view', lambda **kw: seen.append(kw))
    app.session_state.draft = draft
    app.session_state.legacy = legacy
    app.session_state.seed = True
    app.run()
    assert seen[-1]['images'] and seen[-1]['status'].startswith('Current')
    ticket, owner = app.session_state.ticket, app.session_state.owner
    assert STORE.available(owner, ticket)
    app.session_state.seed = False
    app.run()
    assert seen[-1]['ticket'] == ticket and seen[-1]['images']
    copies = [path for path in _original_candidates(PROFILE, content.source.sha256, '.pdf') if path.exists()]
    assert len(copies) == 2
    if lost == 'original':
        for path in copies:
            path.unlink()
    else:
        app.session_state.drop_request = True
    app.run()
    assert not app.exception
    assert seen[-1]['ticket'] is None and not seen[-1]['images']
    assert not seen[-1]['status'].startswith('Current')
    assert not STORE.available(owner, ticket)
    assert any('reviewed incident passage' in item.value for item in app.warning)
    # A fresh authorized registration, not the old ticket, serves after restore.
    if lost == 'original':
        copies[0].write_bytes(raw)
    app.session_state.seed = True
    app.run()
    assert seen[-1]['images'] and STORE.available(owner, app.session_state.ticket)
    assert app.session_state.ticket != ticket


@requires_libreoffice
def test_review_gallery_does_not_paint_if_original_disappears_during_raster(monkeypatch, tmp_path):
    from app import monthly_report_review_preview_ui as ui
    from app.monthly_report_preview_store import STORE
    from app.monthly_report_sources import _original_candidates
    from streamlit.testing.v1 import AppTest

    content, _ = packet(monkeypatch, tmp_path)
    draft = accept_from_editor(content)
    original_copies = [path for path in _original_candidates(PROFILE, content.source.sha256, '.pdf')
                       if path.exists()]
    assert len(original_copies) == 2
    owner = 'incident-review-raster-race'
    ticket = STORE.put(owner, preview_section(draft, 'activity'))
    assert STORE.available(owner, ticket)
    decode = STORE.pages
    decoded = []

    def remove_while_decoding(*args, **kwargs):
        pair = decode(*args, **kwargs)
        assert pair
        if not decoded:
            for path in original_copies:
                path.unlink()
        decoded.extend(pair)
        return pair

    monkeypatch.setattr(ui.STORE, 'pages', remove_while_decoding)
    app = AppTest.from_string("""
import streamlit as st
from app import monthly_report_review_preview_ui as ui
prefix = 'incident-review-race'
draft, ticket, owner = st.session_state.draft, st.session_state.ticket, st.session_state.owner
current = {'ticket': ticket, 'incident_source_scope': draft}
st.session_state[prefix + '_review_draft_preview'] = current
st.session_state.painted = ui._show_ticket(st.container(), owner, current, draft, prefix, stale=False)
""", default_timeout=30)
    app.session_state.draft = draft
    app.session_state.ticket = ticket
    app.session_state.owner = owner
    app.run()
    assert not app.exception
    assert decoded
    assert app.session_state.painted is False
    assert not app.get('imgs')
    assert not STORE.available(owner, ticket)
    assert 'incident-review-race_review_draft_preview' not in app.session_state
    assert any('reviewed incident passage' in item.value for item in app.warning)


@requires_libreoffice
@pytest.mark.parametrize('replacement', ['vendor', 'totals'])
def test_clear_activity_then_accept_other_review_in_preview_word_and_pdf(monkeypatch, tmp_path, replacement):
    from app.monthly_report_source_scope import has_incident_excerpt, invalid_incident_excerpt
    from streamlit.testing.v1 import AppTest
    from tests.test_vendor_payment_technical_excerpt import APP, click

    incident, _ = packet(monkeypatch, tmp_path)
    accepted = accept_from_editor(incident)
    if replacement == 'vendor':
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            for i, line in enumerate(('Vendor service report', 'Service date: 2026-11-13',
                                      'Facility: ' + PROFILE.facilities[0].title,
                                      'Actions: Inspected the backup fan.',
                                      'Bank account: 987654321')):
                page.insert_text((40, 40 + i * 18), line, fontsize=10)
            raw = pdf.tobytes()
        replacement_content, _ = sources.ingest(PROFILE, 'synthetic-replacement.pdf', raw)
        replacement_content = replace(replacement_content, source=replace(
            replacement_content.source, classification='Vendor service', service_date='2026-11-13',
            facility=PROFILE.facilities[0].title, selected_pages=(1,)))
        expected = 'Actions: Inspected the backup fan.'
    else:
        site = PROFILE.facilities[0].title
        raw = ('Work Order,Date,Status,Facility\n'
               f'SYNTHETIC-WO-1,2026-11-03,Completed,{site}\n'
               f'SYNTHETIC-WO-2,2026-11-12,Open,{site}\n').encode()
        replacement_content, _ = sources.ingest(PROFILE, 'synthetic-workorders.csv', raw)
        expected = '2 total, 1 completed, 1 open'

    snippet = """from app.monthly_report_guided import _edit_content
from app.monthly_report_model import BlockSpec
from app.monthly_report_ui import _field
block = blocks['activity_summary']
blocks['activity_summary'] = _edit_content(BlockSpec('activity_summary', 'rich_text'), block, None, 'vendor-test', {}, _field)
st.session_state.draft = replace(draft, blocks=tuple(blocks.values()))"""
    script = APP.replace('st.session_state.draft = replace(draft, blocks=tuple(blocks.values()))', snippet)
    if replacement == 'totals':
        begin, end = script.index('render_vendor_excerpt_review('), script.index(snippet)
        script = (script[:begin] + """from app.monthly_report_upload_ui import render_workorder_metrics
render_workorder_metrics(draft.profile, draft.period, 'vendor-test', (st.session_state.content,), blocks)
""" + script[end:])
    editor = AppTest.from_string(script, default_timeout=30)
    editor.session_state.draft = replace(accepted, sources=accepted.sources + (replacement_content.source,))
    editor.session_state.content = replacement_content
    editor.run()
    assert not editor.exception
    click(editor, 'Clear Activity for this report')
    cleared = editor.session_state.draft
    assert not cleared.blocks[0].text
    assert cleared.blocks[0].references == accepted.blocks[0].references
    if replacement == 'vendor':
        click(editor, 'Find technical passages')
        editor.checkbox[0].check().run()
        click(editor, 'Add reviewed passage to Activity')
    else:
        click(editor, 'Add totals to summary')

    draft = editor.session_state.draft
    block = draft.blocks[0]
    assert expected in block.text and SAFE not in block.text
    assert not set(accepted.blocks[0].references) & set(block.references)
    assert any(ref.startswith(replacement_content.source.id + ':') for ref in block.references)
    assert len(draft.sources) == 2  # Clear does not delete either upload.
    assert not has_incident_excerpt(draft) and not invalid_incident_excerpt(draft)
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf, package.pdf_error
    docx_text = ' '.join(p.text for p in Document(BytesIO(package.docx)).paragraphs)
    assert expected in docx_text and SAFE not in docx_text
    # The in-app review uses the private vector ticket. The legacy download
    # is deliberately rasterized, with only a watermark in the text layer.
    for raw_pdf in (preview_section(draft, 'activity').pdf,
                    preview_report(draft, ticket_only=True).pdf, package.pdf):
        with pymupdf.open(stream=raw_pdf, filetype='pdf') as pdf:
            text = text_norm(' '.join(page.get_text() for page in pdf))
            assert expected in text and SAFE not in text and '987654321' not in text
