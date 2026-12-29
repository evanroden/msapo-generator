"""Explicit no-shared-save alternative at the existing starting review."""
from dataclasses import replace
from secrets import token_urlsafe
from types import SimpleNamespace

from app.monthly_report_private_build import generate_reviewed, read_reviewed_intake, review_prepared

_KEY = '_monthly_staged_private_active'
_REFERENCE_ONLY = 'reference'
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


def _page_review_identity(draft, source, destination, pages, sites):
    """Bind one private page selection to its exact reading and report scope."""
    from dataclasses import asdict
    from hashlib import sha256
    import json
    value = (asdict(draft.profile), draft.period.key,
             source.id, source.sha256, source.fingerprint, destination, tuple(pages), tuple(sites))
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _active_draft(base, evidence, selections, notes):
    from app.monthly_report_content_policy import (
        page_fingerprint, page_requires_deliberate_include, source_page_status,
    )
    from app.monthly_report_model import ResolvedBlock
    from app.monthly_report_setup import merge_blocks
    from app.monthly_report_source_details import KEEP_FACILITY, facility_choice
    from app.monthly_report_source_scope import correct_scope

    sources, routes = list(base.sources), []
    prior_ids = {source.id for source in base.sources}
    site_keys = {site.key for site in base.profile.facilities}
    for c in evidence:
        source = c.source
        if source.id in prior_ids:
            selections.pop(source.id, None)
            continue  # The prior report is already retained as reference evidence.
        choice = selections.get(source.id)
        if not choice or choice == _REFERENCE_ONLY:
            sources.append(replace(source, classification='Reference only', selected_pages=(), client_page_reviews=()))
            continue
        if not isinstance(choice, (tuple, list)) or len(choice) not in (3, 4):
            selections.pop(source.id, None)
            sources.append(replace(source, classification='Reference only', selected_pages=(), client_page_reviews=()))
            continue
        slot, pages, site_review = choice[:3]
        valid_pages = (isinstance(pages, (tuple, list)) and bool(pages)
                       and all(type(page) is int and 1 <= page <= len(source.page_texts) for page in pages)
                       and len(set(pages)) == len(pages))
        valid_sites = isinstance(site_review, (tuple, list)) and all(isinstance(site, str) for site in site_review)
        slots = {'improvements', 'water_reports', 'mbcx_report', 'utility_analysis'}
        if not valid_pages or not valid_sites or slot not in slots:
            selections.pop(source.id, None)
            sources.append(replace(source, classification='Reference only', selected_pages=(), client_page_reviews=()))
            continue
        kinds = tuple(source_page_status(source, page)[0] for page in pages)
        needs_visual = any(kind != 'technical' for kind in kinds)
        expected = _page_review_identity(base, source, slot, pages, site_review)
        if ('pricing' in kinds or (needs_visual and len(choice) != 4)
                or (len(choice) == 4 and choice[3] != expected)):
            selections.pop(source.id, None)
            sources.append(replace(source, classification='Reference only', selected_pages=(), client_page_reviews=()))
            continue
        confirmed = set(site_review)
        existing = facility_choice(source, base.profile)
        if (existing == KEEP_FACILITY or confirmed - site_keys or not (existing or confirmed)
                or (existing and confirmed and existing not in confirmed)):
            selections.pop(source.id, None)
            sources.append(replace(source, classification='Reference only', selected_pages=(), client_page_reviews=()))
            continue
        # Exact preview review authorizes only this source's named current pages.
        classifications = {'improvements': 'Vendor service', 'water_reports': 'Water treatment',
                           'mbcx_report': 'MBCx', 'utility_analysis': 'Utility results'}
        reviewed = replace(source, classification=classifications[slot], selected_pages=pages)
        if confirmed:
            reviewed = correct_scope(reviewed, base.profile, site_review)
        sources.append(replace(reviewed, client_page_reviews=tuple(
            (page, page_fingerprint(reviewed, page)) for page in pages),
            client_page_include_overrides=tuple(
                (page, page_fingerprint(reviewed, page)) for page in pages
                if page_requires_deliberate_include(reviewed, page))))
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


def _apply_approved_pictures(draft, approved):
    """Reapply only exact, still-current picture approvals across draft rebuilds.

    Approvals bind the asset, caption, destination and current source context.
    A changed or missing source simply stops matching and is reviewed again.
    """
    from app.monthly_report_asset_review import (asset_fingerprint, normalize_asset_reviews,
                                                 refresh_asset_source_context,
                                                 source_excluded_asset_indexes,
                                                 source_missing_asset_indexes)
    approved = set(approved)
    blocks = []
    for block in draft.blocks:
        if not block.asset_hashes:
            blocks.append(block)
            continue
        block = normalize_asset_reviews(refresh_asset_source_context(block, draft.sources))
        ineligible = set(source_missing_asset_indexes(block)) | set(
            source_excluded_asset_indexes(block, draft.sources))
        fingerprints = {n: asset_fingerprint(block, n) for n in range(len(block.asset_hashes))}
        if ineligible:
            # An inherited or stamped approval must not stand on this active
            # copy while its source evidence is missing or excluded. Only this
            # copy changes; the immutable base keeps the original approval, so
            # an exact valid re-inclusion recovers it.
            dropped = {fingerprints[n] for n in ineligible}
            block = replace(block,
                            client_asset_reviews=tuple(v for v in block.client_asset_reviews
                                                       if v not in dropped),
                            client_asset_deferrals=tuple(v for v in block.client_asset_deferrals
                                                         if v not in dropped),
                            client_reviewed_fingerprint="")
        matched = tuple(sorted(({fingerprints[n] for n in fingerprints
                                 if n not in ineligible}) & approved))
        if matched:
            block = replace(block,
                            client_asset_reviews=tuple(dict.fromkeys((*block.client_asset_reviews, *matched))),
                            client_reviewed_fingerprint=block.fingerprint,
                            client_asset_deferrals=tuple(v for v in block.client_asset_deferrals
                                                         if v not in matched))
        blocks.append(block)
    return replace(draft, blocks=tuple(blocks))


def _render_matches_reference(rendered, reference):
    """The same content-reference integrity rule the library reader enforces."""
    from app.monthly_report_library import LibraryError, asset_reference
    try:
        return asset_reference(rendered, reference.rsplit(".", 1)[-1]) == reference
    except (LibraryError, ValueError, IndexError):
        return False


def _review_carried_pictures(st, state, draft):
    """Review the exact active draft that Check and Create will validate."""
    from app.monthly_report_asset_review import (asset_fingerprint, pending_asset_indexes,
                                                 refresh_asset_source_context)
    from app.monthly_report_model import used_block_keys
    from app.monthly_report_sections import readable_label

    active = used_block_keys(draft)
    refreshed = tuple(refresh_asset_source_context(block, draft.sources)
                      if block.source != 'Omit' and block.key in active else block
                      for block in draft.blocks)
    pending = tuple((block, pending_asset_indexes(block)) for block in refreshed
                    if block.source != 'Omit' and block.key in active)
    pending = tuple((block, indexes) for block, indexes in pending if indexes)
    if not pending:
        return
    from app.monthly_report_asset_review import source_excluded_asset_indexes, source_missing_asset_indexes
    missing_sources = {block.key: set(source_missing_asset_indexes(block)) for block, _ in pending}
    excluded_pages = {block.key: set(source_excluded_asset_indexes(block, draft.sources)) for block, _ in pending}
    unapprovable = {key: missing_sources.get(key, set()) | excluded_pages.get(key, set())
                    for key in missing_sources}
    assets = dict(state['assets'])
    prefix = state['prefix']
    with st.expander('Check carried pictures', key=prefix + '_carried_pictures', on_change='rerun') as panel:
        if not panel.open:
            st.caption('Open to check the carried pictures before creating files.')
            return
        missing = False
        mismatched = set()
        for block, indexes in pending:
            for index in indexes:
                reference = block.asset_hashes[index]
                rendered = assets.get(reference)
                if rendered is None:
                    missing = True
                    continue
                if not _render_matches_reference(rendered, reference):
                    # Approval must bind what the operator actually saw. Show
                    # the block, never the unverified bytes.
                    mismatched.add((block.key, index))
                    st.caption(readable_label(block.key) + ': the displayed picture does not match '
                               'its content reference, so it cannot be approved. Restore the '
                               'original picture, or replace or remove it in the starting review.')
                    continue
                st.image(rendered, caption=readable_label(block.key))
                if index in missing_sources.get(block.key, ()):
                    st.caption(readable_label(block.key) + ': its original source is missing, so this '
                               'picture cannot be approved. Restore the source file, or replace or '
                               'remove the picture in the starting review.')
                elif index in excluded_pages.get(block.key, ()):
                    st.caption(readable_label(block.key) + ': its linked page is not included in this '
                               'report, so this picture cannot be approved. Include the page, or '
                               'replace or remove the picture.')
        if missing:
            st.caption('A carried picture is unavailable. Return to the starting review and use a verified replacement.')
        approvable = tuple((block, tuple(n for n in indexes
                                         if n not in unapprovable.get(block.key, ())
                                         and (block.key, n) not in mismatched))
                           for block, indexes in pending)
        approvable = tuple((block, indexes) for block, indexes in approvable if indexes)
        if st.button('Use these reviewed pictures', key=prefix + '_approve_pictures',
                     disabled=missing or not approvable):
            approved = set(state.get('approved_pictures', ()))
            approved.update(asset_fingerprint(block, n) for block, indexes in approvable
                            for n in indexes)
            state['approved_pictures'] = tuple(sorted(approved))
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
            raise ValueError('Choose existing pages without detected pricing from this PDF.')
        pages.update(range(start, end + 1))
    return tuple(sorted(pages))


def _format_pages(pages):
    """Format sorted 1-based page numbers back into compact ranges like '1-2, 4'."""
    if not pages:
        return ''
    ranges = []
    start = end = pages[0]
    for page in pages[1:]:
        if page == end + 1:
            end = page
        else:
            ranges.append(f'{start}-{end}' if end > start else str(start))
            start = end = page
    ranges.append(f'{start}-{end}' if end > start else str(start))
    return ', '.join(ranges)


def _disposition_summary(choice, routes, facilities):
    """Describe one PDF's saved private-copy disposition in plain terms."""
    if not choice or choice == _REFERENCE_ONLY or not isinstance(choice, (tuple, list)) or len(choice) < 3:
        return 'Reference only (not included in Word or PDF)'
    slot, pages, site_review = choice[:3]
    dest = routes.get(slot, slot)
    label = f'Pages {_format_pages(tuple(pages))} → {dest}'
    if site_review:
        site_names = ', '.join(facilities.get(site, site) for site in site_review)
        label += f' ({site_names})'
    return label


def _review_pdf(st, state, draft, contents, uploads):
    from hashlib import sha256
    from app.monthly_report_sources import PAGE_DESTINATIONS
    from app.reference_preview import render_reference
    from app.monthly_report_content_policy import source_page_status
    from app.monthly_report_source_details import KEEP_FACILITY, facility_choice

    prefix = state['prefix']
    pdfs = {c.source.id: c.source for c in contents if c.source.suffix == '.pdf'
            and not c.source.attachment_parent_sha256}
    if not pdfs:
        return
    slots = {spec.key for section in draft.sections for spec in section.blocks}
    routes = {'improvements': 'Monthly activity', 'water_reports': 'Water treatment',
              'mbcx_report': 'MBCx', 'utility_analysis': 'Monthly scorecards'}
    facilities = {facility.key: facility.title for facility in draft.profile.facilities}
    if len(pdfs) > 1:
        summary_lines = [
            f'{src.filename}: {_disposition_summary(state["selections"].get(src_id), routes, facilities)}'
            for src_id, src in pdfs.items()
        ]
        st.caption('Saved PDF decisions — ' + ' · '.join(summary_lines))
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
        state['source_changed'] = True
        state['selections'].pop(selected, None)
        state.pop('checked', None)
        st.warning('This PDF changed after intake. Read the current files again.')
        return
    render_reference(key='private_source_' + selected, owner_scope=prefix,
                     title='Current source PDF', raw=raw, filename=source.filename, focus_on_open=True)
    # The generic in-house destination is not offered for vendor evidence.
    choices = tuple(slot for slot in routes if slot in slots and slot in PAGE_DESTINATIONS)
    if not choices:
        return
    existing_site = facility_choice(source, draft.profile)
    # Restore saved per-file widget defaults when returning to a PDF whose
    # widgets were unmounted while inspecting another file, so revisiting
    # a reviewed PDF never silently clears its saved selection.
    session_state = getattr(st, 'session_state', None)
    saved = state['selections'].get(selected)
    if (session_state is not None and isinstance(saved, (tuple, list)) and len(saved) in (3, 4)):
        saved_route, saved_pages, saved_sites = saved[:3]
        if saved_route in choices:
            session_state.setdefault(prefix + '_route_' + selected, saved_route)
        if not existing_site:
            session_state.setdefault(prefix + '_sites_' + selected, list(saved_sites))
        session_state.setdefault(prefix + '_pages_' + selected, _format_pages(tuple(saved_pages)))
        if len(saved) == 4:
            session_state.setdefault(prefix + '_page_review_' + saved[3], True)
    route = st.selectbox('Add checked pages to', choices, format_func=routes.__getitem__,
                         key=prefix + '_route_' + selected)
    selected_sites = ()
    if existing_site == KEEP_FACILITY:
        st.warning('This file names a site outside the selected report. Review its original scope first.')
    elif not existing_site:
        selected_sites = tuple(st.multiselect('Sites this PDF covers', tuple(facilities),
            format_func=facilities.__getitem__, key=prefix + '_sites_' + selected))
    prior = state['selections'].get(selected)
    if (not existing_site and prior and prior != _REFERENCE_ONLY
            and (len(prior) < 3 or tuple(prior[2]) != selected_sites)):
        state['selections'].pop(selected, None)
        state.pop('checked', None)
    available = tuple(i for i, text in enumerate(source.page_texts, 1)
                      if source_page_status(source, i)[0] != 'pricing')
    page_text = st.text_input('Checked pages', placeholder='1, 3-5', max_chars=1000, key=prefix + '_pages_' + selected)
    try:
        pages = _selected_pages(page_text, available)
    except ValueError as exc:
        st.caption(str(exc))
        pages = ()
    flagged = tuple(page for page in pages if source_page_status(source, page)[0] != 'technical')
    receipt = _page_review_identity(draft, source, route, pages, selected_sites)
    confirmed = True
    if flagged:
        st.caption('Some selected pages contain scans, unclear text, or material normally left out. Check each original page.')
        confirmed = st.checkbox(
            'I checked the flagged pages for this report’s sites and month, and confirmed they belong here and contain no pricing.',
            key=prefix + '_page_review_' + receipt)
    prior = state['selections'].get(selected)
    if prior and prior != _REFERENCE_ONLY and (
            len(prior) < 3 or tuple(prior[:3]) != (route, pages, selected_sites)
            or (len(prior) == 4 and prior[3] != receipt) or (flagged and not confirmed)):
        state['selections'].pop(selected, None)
        state.pop('checked', None)
    current_choice = state['selections'].get(selected)
    st.caption(f'Current status for {source.filename}: {_disposition_summary(current_choice, routes, facilities)}.')
    left, right = st.columns(2)
    if left.button('Use these reviewed pages', key=prefix + '_use_' + selected,
                   disabled=not pages or not confirmed or existing_site == KEEP_FACILITY or not (existing_site or selected_sites)):
        state['selections'][selected] = (route, pages, selected_sites, receipt)
        state.pop('checked', None)
        if hasattr(st, 'rerun'):
            st.rerun()
    if right.button('Keep this file as reference only', key=prefix + '_omit_' + selected,
                    disabled=state['selections'].get(selected) in (None, _REFERENCE_ONLY)):
        state['selections'][selected] = _REFERENCE_ONLY
        state.pop('checked', None)
        if hasattr(st, 'rerun'):
            st.rerun()


def _org_chart_missing(draft):
    from app.monthly_report_contact_layout import satisfies as contact_layout_satisfies
    from app.monthly_report_designs import is_master
    if is_master(draft.profile):
        return False
    blocks = {block.key: block for block in draft.blocks}
    for section in draft.sections:
        if not section.included or section.key != 'organization':
            continue
        for spec in section.blocks:
            if spec.key != 'org_chart' or not spec.required:
                continue
            block = blocks.get('org_chart')
            has_extra = bool(block and any(any(c.strip() for row in t.rows for c in row)
                                           for t in block.extra_tables))
            present = bool(block and block.source != 'Omit'
                           and (block.asset_hashes or block.org_nodes or has_extra))
            return not present and not contact_layout_satisfies(draft, section, spec)
    return False


def _private_check_message(check, draft):
    from app.monthly_report_guided import review_message
    if check.code == 'required' and check.block_key == 'org_chart':
        return ('Organization chart is required for this design. Review the carried contact picture '
                'above to use it as the organization chart in this copy, or select the organization '
                'picture before starting a new private copy.')
    return review_message(check, draft)


def render(st, scope, seed, *, container_key, chart_review=None, design_options=()):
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
        st.caption('Nothing is added to the report library or unfinished drafts.')
        if state is None:
            design_choice = None
            if design_options:
                labels = dict(design_options)
                design_choice = (st.radio('Design for this private copy', list(labels), format_func=labels.get,
                                          key=container_key + '_design_' + scope)
                                 if len(labels) > 1 else next(iter(labels)))
                if design_choice == 'master':
                    st.caption('Uses this report’s pinned company master after checking its prepared working copy.')
                else:
                    st.caption('Uses a generic built-in design for this copy.')
            else:
                st.caption('Uses a generic built-in design for this copy.')
            chart_choice = None
            if chart_review and st.toggle('Review the organization picture', key=container_key + '_chart_open_' + scope):
                chart_identity, load_preview = chart_review
                try:
                    picture = load_preview()
                except (ValueError, OSError):
                    st.caption('The original organization picture could not be displayed. It was not selected.')
                else:
                    st.image(picture.data, caption='Organization picture from the starting report')
                    st.caption('This moves the reviewed picture from the contact-list slot to the chart slot in this copy only. Separate contact information stays in place.')
                    if st.checkbox('Use this picture as the organization chart in this private copy',
                                   key=container_key + '_chart_checked_' + scope):
                        chart_choice = chart_identity
                        st.caption('Selected: this picture will populate the Organization chart slot when you start this private copy.')
            if not st.button('Start a private copy', key='monthly_private_stage_start_' + scope):
                return
            state = _new_state(scope)
            try:
                with st.spinner('Starting private copy…'):
                    if design_options:
                        seeded = seed(chart_choice, design_choice)
                        state['design_label'] = labels[design_choice]
                    else:
                        seeded = seed(chart_choice) if chart_choice else seed()
                if len(seeded) == 3:
                    state['draft'], state['assets'], state['starting_reference'] = seeded
                else:
                    state['draft'], state['assets'] = seeded
                if chart_choice:
                    state['chart_assigned'] = True
            except (ValueError, OSError) as exc:
                st.error(str(exc))
                return
            if st.session_state.get(_KEY) is not None:
                return  # A newer private scope was opened while this seed was prepared.
            st.session_state[_KEY] = state
        if state.get('design_label'):
            st.caption('Design: ' + state['design_label'])
        prefix, owner = state['prefix'], state['owner']
        if st.button('Close this private copy', key=prefix + '_close'):
            _retire(st, state)
            return
        uploads = tuple(st.file_uploader('This month’s source files', type=sorted(s[1:] for s in SUPPORTED),
                        accept_multiple_files=True, key=prefix + '_uploads',
                        max_upload_size=uploader_limit_mib(MAX_FILE_BYTES)) or ())
        upload_key = _upload_identity(uploads)
        if upload_key != state.get('upload_key'):
            had_review = bool(state.get('intake') is not None or state.get('selections'))
            discard_reference_scope(prefix)
            state.update(upload_key=upload_key, selections={})
            for key in ('intake', 'checked', 'output_key', 'source_changed'):
                state.pop(key, None)
            if had_review:
                state['reset_notice'] = (
                    'The uploaded file list changed, so prior file readings and page selections were cleared. '
                    'Read the current files and confirm each PDF again.'
                )
            else:
                state.pop('reset_notice', None)
        if state.get('reset_notice'):
            st.warning(state['reset_notice'])
        if uploads and state.get('intake') is None and st.button('Read the current files', key=prefix + '_read'):
            try:
                with st.spinner('Reading current files…'):
                    state['intake'] = read_reviewed_intake(state['draft'].profile, uploads)
                state.pop('reset_notice', None)
            except (ValueError, OSError) as exc:
                st.error(str(exc))
        intake = state.get('intake')
        evidence, messages, receipts = ((intake.contents, intake.messages, intake.receipts)
                                        if intake else ((), (), ()))
        prior_ids = {source.id for source in state['draft'].sources}
        duplicate_prior = any(content.source.id in prior_ids for content in evidence)
        evidence = tuple(content for content in evidence if content.source.id not in prior_ids)
        if duplicate_prior:
            st.caption('The starting report is already retained as reference evidence; it is not added as a current source.')
        if receipts:
            st.caption(f'{len(evidence)} sources read. Only checked pages go into Word and PDF.')
        for message in messages:
            st.caption(message)
        notes = st.text_area('Reviewed notes for Monthly Activity (optional)', key=prefix + '_notes')
        _review_pdf(st, state, state['draft'], evidence, uploads)
        if state.get('source_changed'):
            # An upload's stable widget ID/name/size is not proof of its bytes.
            # Retire the old package before offering a fresh isolated read.
            state.pop('checked', None)
            state.pop('output_key', None)
            if st.session_state.pop(prefix + '_package', None) is not None:
                discard_current_session_pdf_preview(prefix, owner)
            if st.button('Read the current files again', key=prefix + '_reread'):
                try:
                    with st.spinner('Reading current files again…'):
                        fresh = read_reviewed_intake(state['draft'].profile, uploads)
                except (ValueError, OSError) as exc:
                    st.error(str(exc))
                else:
                    if st.session_state.get(_KEY) is not state or state['identity'] != scope:
                        return
                    current_ids = {content.source.id for content in fresh.contents}
                    state['selections'] = {key: value for key, value in state['selections'].items()
                                           if key in current_ids}
                    state['intake'] = fresh
                    state.pop('source_changed', None)
                    state.pop('reset_notice', None)
                    discard_reference_scope(prefix)
                    st.rerun()
        draft, routes = _active_draft(state['draft'], evidence, state['selections'], notes)
        from app.monthly_report_followups import proposal_carryover_available
        if (any(item.category == 'proposal' for item in draft.follow_ups)
                or proposal_carryover_available(draft)):
            from app.monthly_report_docx import _proposal_has_printable_content
            from app.monthly_report_followups import carry_over_proposals, render_followups
            proposal_section = next((section for section in draft.sections
                                     if section.key == 'proposals'), None)
            if (proposal_section is not None and proposal_section.included
                    and not _proposal_has_printable_content(draft, proposal_section)):
                st.markdown('None')
            if proposal_carryover_available(draft) and st.button(
                    'Carry over proposals from the previous report',
                    key=prefix + '_proposals_carry_over'):
                draft = carry_over_proposals(draft)
                carried_blocks = {block.key: block for block in draft.blocks}
                state['draft'] = replace(
                    state['draft'], follow_ups=draft.follow_ups,
                    blocks=tuple(carried_blocks.get(block.key, block)
                                 if block.key in {spec.key for section in draft.sections
                                                  if section.key == 'proposals'
                                                  for spec in section.blocks}
                                 else block for block in state['draft'].blocks))
            def field(key, value):
                st.session_state.setdefault(key, value)
                return key
            draft = render_followups(draft, prefix, field, category='proposal')
            state['draft'] = replace(state['draft'], follow_ups=draft.follow_ups)
        draft = _apply_approved_pictures(draft, state.get('approved_pictures', ()))
        _review_carried_pictures(st, state, draft)
        from app import monthly_report_contact_layout as contact_layout
        if state.get('bind_contact_layout'):
            try:
                draft = contact_layout.bind(draft)
            except ValueError:
                state.pop('bind_contact_layout', None)
        if _org_chart_missing(draft):
            if contact_layout.available(draft):
                st.caption('Organization chart is still empty for this design. You can use the reviewed contact picture to satisfy it in this copy.')
                if st.button('Use the reviewed contact picture as Organization chart in this copy',
                             key=prefix + '_bind_contact_layout'):
                    state['bind_contact_layout'] = True
                    state.pop('checked', None)
                    st.rerun()
            else:
                contact_block = next((b for b in draft.blocks if b.key == 'contact_matrix'), None)
                if contact_block and contact_block.source != 'Omit' and len(contact_block.asset_hashes) == 1:
                    st.caption('Open Check carried pictures above and confirm the contact picture first, then you can use it for Organization chart in this copy.')
        elif state.get('chart_assigned') or state.get('bind_contact_layout'):
            st.caption('Organization chart: populated from the reviewed picture in this private copy.')
        key = (draft.fingerprint, routes, upload_key)
        if state.get('output_key') != key:
            state.pop('output_key', None)
            if st.session_state.pop(prefix + '_package', None) is not None:
                discard_current_session_pdf_preview(prefix, owner)
        package = st.session_state.get(prefix + '_package')
        sources_ready = not state.get('source_changed') and (not uploads or state.get('intake') is not None) and all(
            flag != 'rejected' for _, flag, _ in receipts)
        if not sources_ready:
            if state.get('source_changed'):
                st.caption('Read the current files again before checking this private copy.')
            elif any(flag == 'rejected' for _, flag, _ in receipts):
                st.caption('Remove rejected files and read the current files again before checking this private copy.')
            elif uploads and state.get('intake') is None:
                st.caption('Click Read the current files before checking this private copy.')
        if state.get('checked', (None,))[0] != key and st.button(
                'Check this private copy', key=prefix + '_check', disabled=not sources_ready):
            try:
                with st.spinner('Checking this private copy…'):
                    fingerprint, checks = review_prepared(draft, uploads,
                        reference_assets=state['assets'], page_destinations=routes, intake=intake,
                        starting_reference=state.get('starting_reference'))
            except (ValueError, OSError) as exc:
                st.error(str(exc))
            else:
                if st.session_state.get(_KEY) is not state or state['identity'] != scope:
                    return
                state['checked'] = (key, fingerprint, checks)
        if state.get('checked', (None,))[0] == key:
            _, fingerprint, checks = state['checked']
            for check in checks:
                (st.error if check.blocking else st.warning)(_private_check_message(check, draft))
            accept = not any(not c.blocking for c in checks) or st.checkbox(
                'I checked these warnings', key=prefix + '_accept_' + fingerprint)
            if st.button('Create private Word and PDF', key=prefix + '_create',
                         disabled=not accept or not sources_ready or any(c.blocking for c in checks)):
                try:
                    with st.spinner('Creating private Word and PDF…'):
                        package = generate_reviewed(draft, uploads, reference_assets=state['assets'],
                            page_destinations=routes, expected_fingerprint=fingerprint, intake=intake,
                            starting_reference=state.get('starting_reference'),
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
