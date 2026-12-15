"""Explicit no-shared-save alternative at the existing starting review."""
from dataclasses import replace
from secrets import token_urlsafe
from types import SimpleNamespace

from app.monthly_report_private_build import generate_reviewed, read_reviewed_intake, review_prepared

_KEY = '_monthly_staged_private_active'
_PAINTED = '_monthly_staged_private_painted'


def begin(st):
    st.session_state.pop(_PAINTED, None)


def finish(st):
    # A render that returns before the private block (busy, transient gate)
    # must not destroy an active session; only an observed closed gate or an
    # identity mismatch retires it.
    st.session_state.pop(_PAINTED, None)


def retire_if_active(st):
    _retire(st)


def active_on_this_render(st):
    return bool(st.session_state.get(_PAINTED) and st.session_state.get(_KEY))


def _retire(st, expected=None):
    old = st.session_state.get(_KEY)
    if old is None or (expected is not None and old is not expected):
        return
    st.session_state.pop(_KEY, None)
    from app.monthly_report_output_ui import discard_current_session_pdf_preview
    from app.reference_preview import discard_reference_scope
    prefix = old['prefix']
    discard_reference_scope(prefix)
    discard_current_session_pdf_preview(prefix, old['owner'])
    for key in tuple(st.session_state):
        if key.startswith(prefix + '_'):
            st.session_state.pop(key, None)


def _new_state(identity):
    owner = token_urlsafe(24)
    return {'identity': identity, 'owner': owner, 'prefix': 'private_stage_' + owner,
            'selections': {}}


def _upload_identity(uploads):
    # Native file IDs make warm browsing cheap. Authorizing/exporting output
    # independently reparses exact bytes and verifies the extracted evidence.
    return tuple((getattr(item, 'file_id', None), item.name, item.size) for item in uploads)


def _active_draft(base, evidence, selections, notes, facility_choices=None):
    from app.monthly_report_content_policy import page_fingerprint
    from app.monthly_report_model import ResolvedBlock
    from app.monthly_report_setup import merge_blocks

    sources, routes = [], []
    facility_choices = facility_choices or {}
    known_sites = {facility.title.casefold() for facility in base.profile.facilities}
    for c in evidence:
        source = c.source
        scope_choice = facility_choices.get(source.id, '')
        if scope_choice == 'reference' or (scope_choice or source.facility).strip().casefold() not in known_sites:
            selections.pop(source.id, None)
            sources.append(replace(source, classification='Reference only', selected_pages=(), client_page_reviews=()))
            continue
        if scope_choice:
            source = replace(source, facility=scope_choice)
        choice = selections.get(source.id)
        if not choice:
            sources.append(replace(source, classification='Reference only', selected_pages=(), client_page_reviews=()))
            continue
        slot, pages, *reviewed_sites = choice
        # Exact preview review authorizes only this source's named current
        # pages. Site/period, unreadable pages and pricing keep normal gates.
        classifications = {'improvements': 'Vendor service', 'water_reports': 'Water treatment',
                           'mbcx_report': 'MBCx', 'utility_analysis': 'Utility results'}
        reviewed = replace(source, classification=classifications[slot], selected_pages=pages)
        if reviewed_sites and reviewed_sites[0]:
            from app.monthly_report_source_details import KEEP_FACILITY, facility_choice
            from app.monthly_report_source_scope import correct_scope
            existing = facility_choice(source, base.profile)
            if existing == KEEP_FACILITY:
                raise ValueError('This source names a site outside the selected report. Review its original scope first.')
            if existing and existing not in reviewed_sites[0]:
                raise ValueError('The confirmed sites do not include the source’s named site.')
            reviewed = correct_scope(reviewed, base.profile, reviewed_sites[0])
        sources.append(replace(reviewed, client_page_reviews=tuple(
            (page, page_fingerprint(reviewed, page)) for page in pages)))
        routes.extend((source.id, slot, page) for page in pages)
    slots = {slot for _, slot, _ in routes}
    blocks = {block.key: block for block in base.blocks}
    if notes.strip():
        slots.add('activity_summary')
        new = ResolvedBlock('activity_summary', 'This month', text=notes.strip())
        blocks[new.key] = merge_blocks(blocks.get(new.key), new)
    included = {section.key for section in base.sections if any(spec.key in slots for spec in section.blocks)}
    draft = replace(base, sources=tuple(sources), blocks=tuple(blocks.values()),
                    sections=tuple(replace(section, included=True) if section.key in included else section
                                   for section in base.sections),
                    omitted_sections=tuple(k for k in base.omitted_sections if k not in included))
    return draft, tuple(routes)


def _review_carried_pictures(st, state):
    from app.monthly_report_asset_review import approve_all_assets, pending_asset_indexes
    from app.monthly_report_model import used_block_keys
    from app.monthly_report_sections import readable_label

    draft = state['draft']
    active = used_block_keys(draft)
    pending = tuple((block, pending_asset_indexes(block)) for block in draft.blocks
                    if block.source != 'Omit' and block.key in active)
    pending = tuple((block, indexes) for block, indexes in pending if indexes)
    if not pending:
        return
    assets = dict(state['assets'])
    prefix = state['prefix']
    with st.expander('Check carried pictures', key=prefix + '_carried_pictures', on_change='rerun') as panel:
        if not panel.open:
            st.caption('Open to check the carried pictures before creating files.')
            return
        missing = False
        for block, indexes in pending:
            for index in indexes:
                rendered = assets.get(block.asset_hashes[index])
                if rendered is None:
                    missing = True
                    continue
                st.image(rendered, caption=readable_label(block.key))
        if missing:
            st.caption('A carried picture is unavailable. Return to the starting review and use a verified replacement.')
        if st.button('Use these reviewed pictures', key=prefix + '_approve_pictures', disabled=missing):
            keys = {block.key for block, _ in pending}
            state['draft'] = replace(draft, blocks=tuple(approve_all_assets(block) if block.key in keys else block
                                                        for block in draft.blocks))
            st.rerun()


def _selected_pages(value, available):
    import re
    allowed = set(available)
    pages = set()
    for item in value.split(',') if value.strip() else ():
        spec = re.fullmatch(r'\s*(\d{1,3})(?:\s*[-–]\s*(\d{1,3}))?\s*', item)
        if spec is None:
            raise ValueError('Enter page numbers or ranges, for example 1, 3-5.')
        start = int(spec[1])
        end = int(spec[2]) if spec[2] else start
        if end < start or not set(range(start, end + 1)).issubset(allowed):
            raise ValueError('Choose only readable report pages from this PDF.')
        pages.update(range(start, end + 1))
    return tuple(sorted(pages))


def _review_pdf(st, state, draft, contents, uploads, facility_choices):
    from hashlib import sha256
    from app.monthly_report_sources import PAGE_DESTINATIONS
    from app.reference_preview import render_reference
    from app.monthly_report_content_policy import page_status
    from app.monthly_report_source_details import KEEP_FACILITY, facility_choice

    prefix = state['prefix']
    pdfs = {c.source.id: c.source for c in contents if c.source.suffix == '.pdf'
            and not c.source.attachment_parent_sha256}
    if not pdfs:
        return
    selected = (next(iter(pdfs)) if len(pdfs) == 1 else
                st.selectbox('PDF pages to review', ('', *pdfs),
                             format_func=lambda key: pdfs[key].filename if key else 'Choose a PDF',
                             key=prefix + '_current_pdf'))
    if not selected:
        return
    source = pdfs[selected]
    raw = next((data for item in uploads if item.name == source.filename
                and (data := item.getvalue()) and sha256(data).hexdigest() == source.sha256), None)
    if raw is None:
        st.warning('This PDF changed after intake. Read the current files again.')
        return
    render_reference(key='private_source_' + selected, owner_scope=prefix,
                     title='Current source PDF', raw=raw, filename=source.filename, focus_on_open=True)
    scope_choice = facility_choices.get(source.id, source.facility)
    if scope_choice == 'reference' or scope_choice.strip().casefold() not in {
            facility.title.casefold() for facility in draft.profile.facilities}:
        st.caption('Confirm the site to use pages from this file in the report.')
        return
    slots = {spec.key for section in draft.sections for spec in section.blocks}
    routes = {'improvements': 'Monthly activity', 'water_reports': 'Water treatment',
              'mbcx_report': 'MBCx', 'utility_analysis': 'Monthly scorecards'}
    # The generic in-house destination is not offered for vendor evidence.
    choices = tuple(slot for slot in routes if slot in slots and slot in PAGE_DESTINATIONS)
    if not choices:
        return
    route = st.selectbox('Add checked pages to', choices, format_func=routes.__getitem__,
                         key=prefix + '_route_' + selected)
    existing_site = facility_choice(source, draft.profile)
    selected_sites = ()
    if existing_site == KEEP_FACILITY:
        st.warning('This file names a site outside the selected report. Review its original scope first.')
    elif not existing_site:
        facilities = {facility.key: facility.title for facility in draft.profile.facilities}
        selected_sites = tuple(st.multiselect('Sites this PDF covers', tuple(facilities),
            format_func=facilities.__getitem__, key=prefix + '_sites_' + selected))
    available = tuple(i for i, text in enumerate(source.page_texts, 1)
                      if page_status(text, unreadable=i in source.needs_vision)[0] == 'technical')
    page_text = st.text_input('Checked pages', placeholder='1, 3-5', max_chars=1000, key=prefix + '_pages_' + selected)
    try:
        pages = _selected_pages(page_text, available)
    except ValueError as exc:
        st.caption(str(exc))
        pages = ()
    left, right = st.columns(2)
    if left.button('Use these reviewed pages', key=prefix + '_use_' + selected,
                   disabled=not pages or existing_site == KEEP_FACILITY or not (existing_site or selected_sites)):
        state['selections'][selected] = (route, pages, selected_sites)
        state.pop('checked', None)
    if right.button('Keep this file as reference only', key=prefix + '_omit_' + selected,
                    disabled=selected not in state['selections']):
        state['selections'].pop(selected, None)
        state.pop('checked', None)


def render(st, scope, seed, *, container_key):
    from app.monthly_report_sources import MAX_FILE_BYTES, SUPPORTED
    from app.reference_preview import discard_reference_scope
    from app.monthly_report_output_ui import (MAX_INLINE_FINAL_PDF_BYTES,
        discard_current_session_pdf_preview, render_current_session_pdf_preview,
        replace_current_session_pdf_package)
    from app.monthly_report_upload_limits import uploader_limit_mib

    st.session_state[_PAINTED] = True
    state = st.session_state.get(_KEY)
    if state and state['identity'] != scope:
        _retire(st, state)
        state = None
    with st.expander('Build a private copy without saving', key=container_key):
        st.caption('Uses the built-in layout, not the installed design. Nothing is added to the report library or unfinished drafts.')
        if state is None:
            if not st.button('Start a private copy', key='monthly_private_stage_start_' + scope):
                return
            state = _new_state(scope)
            try:
                state['draft'], state['assets'] = seed()
            except (ValueError, OSError) as exc:
                st.error(str(exc))
                return
            if st.session_state.get(_KEY) is not None:
                return  # A newer private scope was opened while this seed was prepared.
            st.session_state[_KEY] = state
        prefix, owner = state['prefix'], state['owner']
        if st.button('Close this private copy', key=prefix + '_close'):
            _retire(st, state)
            return
        uploads = tuple(st.file_uploader('This month’s source files', type=sorted(s[1:] for s in SUPPORTED),
                        accept_multiple_files=True, key=prefix + '_uploads',
                        max_upload_size=uploader_limit_mib(MAX_FILE_BYTES)) or ())
        upload_key = _upload_identity(uploads)
        if upload_key != state.get('upload_key'):
            discard_reference_scope(prefix)
            state.update(upload_key=upload_key, selections={})
            for key in ('intake', 'checked', 'output_key'):
                state.pop(key, None)
        if uploads and state.get('intake') is None and st.button('Read the current files', key=prefix + '_read'):
            try:
                state['intake'] = read_reviewed_intake(state['draft'].profile, uploads)
            except (ValueError, OSError) as exc:
                st.error(str(exc))
        intake = state.get('intake')
        evidence, messages, receipts = ((intake.contents, intake.messages, intake.receipts)
                                        if intake else ((), (), ()))
        if receipts:
            st.caption(f'{len(evidence)} sources read. Only checked pages go into Word and PDF.')
        for message in messages:
            st.caption(message)
        _review_carried_pictures(st, state)
        names = [f.title for f in state['draft'].profile.facilities]
        known = {name.casefold() for name in names}
        needs_scope = [c.source for c in evidence
                       if c.source.facility.strip().casefold() not in known]
        facility_choices = {}
        if needs_scope:
            st.caption('Confirm the site for these files; unconfirmed files stay reference only.')
            for source in needs_scope:
                picked = st.selectbox('Site for ' + source.filename, ('', *names, 'Keep as reference only'),
                                      key=prefix + '_facility_' + source.id)
                if picked:
                    facility_choices[source.id] = ('reference' if picked == 'Keep as reference only' else picked)
        notes = st.text_area('Reviewed notes for Monthly Activity (optional)', key=prefix + '_notes')
        _review_pdf(st, state, state['draft'], evidence, uploads, facility_choices)
        draft, routes = _active_draft(state['draft'], evidence, state['selections'], notes, facility_choices)
        key = (draft.fingerprint, routes, upload_key)
        if state.get('output_key') != key:
            state.pop('output_key', None)
            if st.session_state.pop(prefix + '_package', None) is not None:
                discard_current_session_pdf_preview(prefix, owner)
        package = st.session_state.get(prefix + '_package')
        sources_ready = (not uploads or state.get('intake') is not None) and all(
            flag != 'rejected' for _, flag, _ in receipts)
        if state.get('checked', (None,))[0] != key and st.button(
                'Check this private copy', key=prefix + '_check', disabled=not sources_ready):
            try:
                fingerprint, checks = review_prepared(draft, uploads,
                    reference_assets=state['assets'], page_destinations=routes, intake=intake)
            except (ValueError, OSError) as exc:
                st.error(str(exc))
            else:
                if st.session_state.get(_KEY) is not state or state['identity'] != scope:
                    return
                state['checked'] = (key, fingerprint, checks)
        if state.get('checked', (None,))[0] == key:
            _, fingerprint, checks = state['checked']
            for check in checks:
                (st.error if check.blocking else st.warning)(check.message)
            accept = not any(not c.blocking for c in checks) or st.checkbox(
                'I checked these warnings', key=prefix + '_accept_' + fingerprint)
            if st.button('Create private Word and PDF', key=prefix + '_create',
                         disabled=not accept or not sources_ready or any(c.blocking for c in checks)):
                try:
                    package = generate_reviewed(draft, uploads, reference_assets=state['assets'],
                        page_destinations=routes, expected_fingerprint=fingerprint, intake=intake,
                        acknowledged_fingerprint=fingerprint if accept else '')
                except (ValueError, OSError) as exc:
                    st.error(str(exc))
                else:
                    if st.session_state.get(_KEY) is not state or state['identity'] != scope:
                        return
                    replace_current_session_pdf_package(prefix, owner, package)
                    state['output_key'] = key
        if package is not None and state.get('output_key') == key:
            st.download_button('Download private Word', package.docx, package.docx_name,
                               mime='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                               key=prefix + '_word', on_click='ignore')
            if package.pdf:
                st.download_button('Download private PDF', package.pdf, package.pdf_name,
                                   mime='application/pdf', key=prefix + '_pdf', on_click='ignore')
                if len(package.pdf) <= MAX_INLINE_FINAL_PDF_BYTES:
                    render_current_session_pdf_preview(package, SimpleNamespace(fingerprint=package.fingerprint),
                        prefix, session_scope=owner, heading='Exact private PDF',
                        description='This copy is not saved to shared history. The PDF preview does not verify native Word layout.')
                else:
                    st.caption('This PDF exceeds the exact in-app preview limit. Download opens the full PDF.')
            elif package.pdf_error:
                st.warning(package.pdf_error)
