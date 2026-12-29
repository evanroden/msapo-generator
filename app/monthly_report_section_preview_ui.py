"""Viewport-driven section previews with bounded work and disposable shared cache."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from threading import BoundedSemaphore
from time import monotonic, sleep
from uuid import uuid4

import streamlit as st

from app import monthly_report_library as library
from app import monthly_report_section_assembly_cache as assembly_cache
from app.monthly_report_render_jobs import RenderBusy, cancel_queued_preview, queue_state
from app.monthly_report_preview import (
    _section_scope, preview_page, preview_section, section_preview_fingerprint,  # noqa: F401 (tests patch preview_page here)
)
from app.monthly_report_preview_store import STORE, PreviewTicket
from app.monthly_report_source_view_runtime import source_revision_identity
from app.monthly_report_preview_view import render_view, viewport
from app.monthly_report_preview_preparation import eligible, refresh_preparation


PREVIEW_HEIGHT = 760
# Only lightweight tickets live in session state. PDFs and visible page rasters
# are bounded across all visitors by STORE, rather than once for each session.
ORDERED_CACHE_BYTES = 256 * 1024
DEBOUNCE_SECONDS = 0.75
# Successor work yields to the current editor and is bounded per preview,
# across resolutions, as well as by the existing process-wide store limit.
RASTER_BATCH_PAGES = 8
NEXT_RASTER_PAGES = 8
NEXT_RASTER_BYTES = 8 * 1024 * 1024
_PREVIEW_WORKER = ThreadPoolExecutor(max_workers=3, thread_name_prefix='report-preview')
# Three *waiting* workers only: work_slot still admits one heavy assembly.
_PREVIEW_SLOT = BoundedSemaphore(3)


def _build_preview_entry(draft, section_key, assets, title, owner=None,
                         is_current=None, revision=None, prepare_initial=False, release_slot=True):
    def loader(ref):
        return assets.get(ref) or library.read_asset(draft.profile.contract, draft.profile.key, ref)
    try:
        if is_current is not None and not is_current():
            return {'busy': True}
        # Include unsaved asset bytes, not just their reference labels, in the
        # session-scoped reuse key. Library-backed assets are SHA-verified.
        asset_versions = tuple(sorted((ref, hashlib.sha256(raw).digest())
                                      for ref, raw in assets.items())) if owner else ()
        with assembly_cache.owner_scope(owner, asset_versions):
            if is_current is None:
                preview = preview_section(draft, section_key, loader)
            else:
                preview = preview_section(draft, section_key, loader,
                                          owner=(owner, section_key), revision=revision,
                                          is_current=is_current)
        if is_current is not None and not is_current():
            return {'busy': True}  # Never publish an obsolete computed PDF.
        ticket = STORE.put(owner or uuid4().hex, preview)
        if prepare_initial and is_current is not None and is_current():
            # The Sources editor has no preview component to poll for this
            # speculative task. Warm the next cover's first page in the same
            # bounded worker so it is ready before navigation.
            try:
                from app.monthly_report_render_jobs import work_slot
                with work_slot(preview=True, wait_seconds=0):
                    STORE.prepare_next_page(owner, ticket, dpi=120, is_current=is_current,
                                            preferred_index=ticket.initial_page)
            except (RenderBusy, OSError, ValueError, RuntimeError):
                pass  # The valid PDF can still use ordinary visible-page rendering.
            if not is_current():
                STORE.discard(owner, ticket)
                return {'busy': True}
        from app.monthly_report_source_scope import has_incident_excerpt
        from app.monthly_report_capital_replacement import has_bound_replacement
        entry = {'ticket': ticket, 'pages': ticket.pages}
        if has_incident_excerpt(draft):
            entry['requires_incident_originals'] = True
        if has_bound_replacement(draft):
            # The registered request already owns the scoped draft. Keep only
            # source requirements beside its bounded preview ticket.
            entry['requires_capital_originals'] = True
        return entry
    except RenderBusy:
        return {'busy': True}
    except Exception as exc:
        return {'error': str(exc) if isinstance(exc, ValueError) else
                'The section preview could not update. Your edits are still here. Retry the preview when ready.'}
    finally:
        if release_slot:
            _PREVIEW_SLOT.release()


def _build_latest_source_cover(state, owner):
    """Coalesce a small number of source edits inside the admitted worker.

    Sources has no mounted preview to deliver a heartbeat. If an edit
    supersedes an in-flight cover, use the newest request before releasing
    this worker; the main thread still validates its exact generation before
    publishing the result. Work and retries stay bounded by the same slot.
    """
    fingerprint, generation = '', 0
    try:
        attempts, registration_deadline = 0, monotonic() + 1
        while attempts < 3:
            request = state.get('requests', {}).get('cover')
            latest = state.get('wanted', {}).get('cover')
            current_generation = state.get('generations', {}).get('cover', 0)
            registered_generation = state.get('request_generations', {}).get('cover')
            if not request or request[0] != latest or registered_generation != current_generation:
                if not state.get('paged_sources') or monotonic() >= registration_deadline:
                    break
                # The editor registers a fingerprint before it finishes the
                # matching scoped payload. Wait briefly instead of reusing an
                # old request or spending the conversion retry budget on it.
                sleep(.01)
                continue
            fingerprint, draft, assets, title = request
            generation = current_generation
            attempts += 1
            def current():
                return (state.get('owner') == owner and eligible(state, 'cover')
                        and state.get('wanted', {}).get('cover') == fingerprint
                        and state.get('generations', {}).get('cover', 0) == generation
                        and state.get('request_generations', {}).get('cover') == generation)
            entry = _build_preview_entry(draft, 'cover', assets, title, owner,
                                         current, fingerprint, True, False)
            if current():
                if entry.get('busy') and state.get('paged_sources') and attempts < 3:
                    # No source-page preview heartbeat exists to restart a
                    # temporarily busy job. Retry briefly within this slot.
                    sleep(.1 * attempts)
                    continue
                return {'_prefetch_fingerprint': fingerprint,
                        '_prefetch_generation': generation, **entry}
            if isinstance(entry.get('ticket'), PreviewTicket):
                STORE.discard(owner, entry['ticket'])
            if not state.get('paged_sources'):
                break
            registration_deadline = monotonic() + 1
        return {'_prefetch_fingerprint': fingerprint, '_prefetch_generation': generation,
                'busy': True}
    finally:
        _PREVIEW_SLOT.release()


def _discard(state, entry):
    if isinstance(entry.get('ticket'), PreviewTicket):
        STORE.discard(state.get('owner'), entry['ticket'])
        for field in ('raster_limited', 'raster_speculative_limited'):
            state.get(field, set()).discard(entry['ticket'].key)


def _remember_previous_preview(state, section, entry):
    """Keep at most one *same-report* last-good PDF for visible refreshes.

    Tickets, not PDF/raster bytes, are held in session. A previous preview is
    never passed off as a current ready render. Older stale tickets are dropped.
    """
    if not isinstance(entry.get('ticket'), PreviewTicket):
        return
    if (entry.get('requires_incident_originals') or entry.get('incident_source_scope') is not None
            or entry.get('requires_capital_originals') or entry.get('capital_source_scope') is not None):
        # Source-bound content must never be a fallback for a new revision.
        _discard(state, entry)
        return
    old = state.setdefault('last_good', {})
    for key, previous in tuple(old.items()):
        _discard(state, previous)
        del old[key]
    if isinstance(entry.get('ticket'), PreviewTicket) and STORE.available(state.get('owner'), entry['ticket']):
        old[section] = entry


def _reset_report_preview_identity(state, identity):
    """A different report may never inherit another contract/month's image."""
    if state.get('report_identity') == identity:
        return
    for entry in tuple(state.get('cache', {}).values()):
        _discard(state, entry)
    for entry in tuple(state.get('last_good', {}).values()):
        _discard(state, entry)
    for field in ('wanted', 'queue', 'cache', 'requests', 'last_good', 'capacity_waiting',
                  'visible', 'page_requests', 'ready_after', 'timers',
                  'generations', 'request_generations', 'source_revisions'):
        state[field] = {}
    state['report_identity'] = identity
    state['preparing'] = ()
    state['raster_limited'] = set()
    state['raster_speculative_limited'] = set()
    state['preparation_order'] = ()
    # A worker already running on the old report is discarded when complete,
    # because its obsolete wanted fingerprint is no longer registered.


def _sync_preview_order(state, order):
    """Retire excluded panes before any queued or late work can publish."""
    removed = set(state.get('preparation_order', ())) - set(order)
    state['preparation_order'] = order
    for section in removed:
        cancel_queued_preview((state['owner'], section))
        for field in ('cache', 'last_good'):
            _discard(state, state.get(field, {}).pop(section, {}))
        for field in ('wanted', 'queue', 'requests', 'visible', 'page_requests', 'capacity_waiting',
                      'ready_after', 'timers', 'generations', 'request_generations', 'source_revisions'):
            state.get(field, {}).pop(section, None)
    state['preparing'] = tuple(key for key in state.get('preparing', ())
                               if key not in removed)
    # Keep the monotonic sequence and the running future: its completion
    # must be harvested and discarded, even if the same section is restored.


def _bound_ordered_preview_cache(state):
    cache = state['cache']
    # Drop legacy raster/PDF copies, including oversized single entries. Cache
    # eviction is a cache miss, never a permanent "render failed" result.
    for key, entry in list(cache.items()):
        if 'html' in entry or 'preview' in entry:
            del cache[key]
    while len(cache) > 16 or sum(len(str(value)) for value in cache.values()) > ORDERED_CACHE_BYTES:
        key = next(iter(cache))
        _discard(state, cache.pop(key))


def _is_visible(state, section):
    # Pure queue callers predating viewport tracking do not have this mapping.
    return (state.get('visible', {}).get(section, 'visible' not in state)
            or state.get('paged_active') == section)


def _preparation_dpi(state, section, ticket):
    view = _current_page_request(state, section, ticket)
    if view and view.get('dpi') in (96, 120, 150):
        return view['dpi']
    # A hidden successor has no viewport yet. Its pane has the same width as
    # the visible section, so use that validated viewport's resolution rather
    # than warming 120 dpi and missing the cache on typical 96/150 dpi screens.
    for key in reversed(state.get('preparation_order', ())):
        current = state.get('page_requests', {}).get(key, {})
        if state.get('visible', {}).get(key) and current.get('dpi') in (96, 120, 150):
            return current['dpi']
    return 120


def _prepare_raster_page(owner, ticket, dpi, max_prepared_bytes, is_current):
    from app.monthly_report_render_jobs import work_slot
    try:
        # Warm a small batch without waiting for a browser heartbeat between
        # pages. Release admission and check cancellation after every page
        # so visible work can take the next lease.
        for _ in range(RASTER_BATCH_PAGES):
            if not is_current():
                return 'obsolete'
            with work_slot(preview=True, wait_seconds=0):
                result = STORE.prepare_next_page(owner, ticket, dpi=dpi, is_current=is_current,
                                                 preferred_index=ticket.initial_page,
                                                 max_prepared_bytes=max_prepared_bytes)
            if result == 'limited' and max_prepared_bytes is not None:
                return 'speculative_limit'
            if result != 'preparing':
                return result
            if max_prepared_bytes is not None:
                warm = STORE.prepared_pages(owner, ticket, dpi=dpi)
                if warm is None:
                    return 'obsolete'
                if ticket.initial_page in warm and len(warm) >= NEXT_RASTER_PAGES:
                    return 'preparing'
        return 'preparing'
    except RenderBusy:
        return 'busy'
    except (OSError, ValueError):
        return 'speculative_limit' if max_prepared_bytes is not None else 'limited'
    finally:
        _PREVIEW_SLOT.release()


def _visible_previews_ready(state):
    visible = [key for key in state.get('preparation_order', ()) if _is_visible(state, key)]
    return bool(visible) and all(
        state.get('cache', {}).get(key)
        and state['cache'][key].get('fingerprint') == state.get('wanted', {}).get(key)
        and isinstance(state['cache'][key].get('ticket'), PreviewTicket)
        and not state['cache'][key].get('error') for key in visible)


def _raster_candidates(state):
    """Current panes first, then the open page's neighbours, next page first."""
    order = state.get('preparation_order', ())
    current = tuple(key for key in order if _is_visible(state, key))
    following = tuple(key for key in state.get('preparing', ()) if key in order
                      and key not in current) if _visible_previews_ready(state) else ()
    return current + following


def _advance_raster_preparation(state):
    running = state.get('raster_running')
    if running:
        key, ticket, future = running
        if not future.done():
            return
        try:
            outcome = future.result()
        except Exception:
            outcome = 'limited'
        state['raster_running'] = None
        still_current = state.get('cache', {}).get(key, {}).get('ticket') == ticket
        if outcome == 'limited' and still_current:
            state.setdefault('raster_limited', set()).add(ticket.key)
        if outcome == 'speculative_limit' and still_current:
            state.setdefault('raster_speculative_limited', set()).add(ticket.key)
        if outcome == 'busy':
            state['raster_retry_after'] = monotonic() + 2
    if (state.get('running')
            or any(_is_visible(state, key) for key in state.get('queue', {}))
            or monotonic() < state.get('raster_retry_after', 0)):
        return
    for key in _raster_candidates(state):
        if not isinstance(state.get('cache', {}).get(key, {}).get('ticket'), PreviewTicket):
            continue
        entry = _current_entry(state, key)
        if not entry or entry.get('error'):
            continue
        ticket = entry['ticket']
        # A physically visible one-page pane decodes its page for delivery
        # below. An active but off-screen pane still needs its page warmed.
        speculative = not _is_visible(state, key)
        if ticket.pages <= 1 and state.get('visible', {}).get(key):
            continue
        if ticket.key in state.get('raster_limited', ()):
            continue
        dpi = _preparation_dpi(state, key, ticket)
        warm = STORE.prepared_pages(state['owner'], ticket, dpi=dpi)
        if (warm is None or len(warm) == ticket.pages
                or (speculative and (ticket.key in state.get('raster_speculative_limited', ())
                    or (ticket.initial_page in warm and len(warm) >= NEXT_RASTER_PAGES)))):
            continue
        if not _PREVIEW_SLOT.acquire(False):
            return
        owner, fingerprint = state['owner'], state['wanted'].get(key)
        generation = state.get('generations', {}).get(key, 0)
        def is_current(key=key, ticket=ticket, fingerprint=fingerprint, generation=generation,
                       dpi=dpi, speculative=speculative):
            if speculative:
                allowed = (key in state.get('preparing', ()) and _visible_previews_ready(state)
                           and not any(_is_visible(state, queued) for queued in state.get('queue', {}))
                           and not (state.get('running') and _is_visible(state, state['running'][0])))
            else:
                allowed = _is_visible(state, key)
            return (state.get('owner') == owner
                    and allowed
                    and state['wanted'].get(key) == fingerprint
                    and state.get('generations', {}).get(key, 0) == generation
                    and state.get('cache', {}).get(key, {}).get('ticket') == ticket
                    and _preparation_dpi(state, key, ticket) == dpi)
        try:
            from app.monthly_report_testing import scope
            if scope() is not None:
                from contextvars import copy_context
                future = _PREVIEW_WORKER.submit(copy_context().run, _prepare_raster_page,
                                                owner, ticket, dpi,
                                                NEXT_RASTER_BYTES if speculative else None, is_current)
            else:
                future = _PREVIEW_WORKER.submit(_prepare_raster_page, owner, ticket, dpi,
                                                NEXT_RASTER_BYTES if speculative else None, is_current)
        except Exception:
            _PREVIEW_SLOT.release()
            return
        state['raster_running'] = (key, ticket, future)
        return


def _background_preparation_pending(state, section):
    """Keep visible heartbeat alive through queued work and admission retries."""
    if not _is_visible(state, section):
        return False
    if state.get('raster_running'):
        return True
    running = state.get('running')
    if running and running[0] in state.get('preparing', ()):
        return True
    if any(eligible(state, key) for key in state.get('queue', {})):
        return True
    # A busy worker clears running before its retry deadline. Missing warm
    # pages still need a receipt even when there is no next included section.
    for key in _raster_candidates(state):
        entry = _current_entry(state, key)
        ticket = entry.get('ticket') if entry and not entry.get('error') else None
        if (not isinstance(ticket, PreviewTicket)
                or (ticket.pages <= 1 and state.get('visible', {}).get(key))
                or ticket.key in state.get('raster_limited', ())):
            continue
        dpi = _preparation_dpi(state, key, ticket)
        warm = STORE.prepared_pages(state['owner'], ticket, dpi=dpi)
        speculative = not _is_visible(state, key)
        if (warm is not None and len(warm) < ticket.pages
                and (not speculative or (ticket.key not in state.get('raster_speculative_limited', ())
                     and (ticket.initial_page not in warm or len(warm) < NEXT_RASTER_PAGES)))):
            return True
    return False


def _advance_preview_queue(state):
    running = state.get('running')
    if running and running[2].done():
        section, fingerprint, future = running
        try:
            entry = future.result()
        except Exception:
            entry = {'error': 'The section preview could not update. Your edits are still here.'}
        source_prefetch = '_prefetch_fingerprint' in entry
        prepared_fingerprint = entry.pop('_prefetch_fingerprint', fingerprint)
        prepared_generation = entry.pop('_prefetch_generation', state.get('running_generation', 0))
        # Fingerprint equality alone is insufficient after A -> B -> A while
        # A#1 is in flight. Only the exact admitted request generation can
        # publish A#3's result, including its labels and raster ticket.
        if (eligible(state, section) and state['wanted'].get(section) == prepared_fingerprint
                and state.get('generations', {}).get(section, 0)
                    == prepared_generation):
            if entry.get('busy'):
                request = (state.get('requests', {}).get(section)
                           if source_prefetch else state.get('running_request'))
                if request is not None and eligible(state, section):
                    state['queue'].setdefault(section, request)
                    state.setdefault('capacity_waiting', {})[section] = (
                        prepared_fingerprint, prepared_generation)
                    state['retry_after'] = monotonic() + 2
            else:
                state.get('capacity_waiting', {}).pop(section, None)
                queued = state['queue'].get(section)
                if queued and queued[0] == prepared_fingerprint:
                    state['queue'].pop(section, None)
                previous = state['cache'].pop(section, {})
                _discard(state, previous)
                state['cache'][section] = {'fingerprint': prepared_fingerprint, **entry}
                if not entry.get('error'):
                    past = state.setdefault('last_good', {}).pop(section, {})
                    _discard(state, past)
        else:
            _discard(state, entry)
        state['running'] = None
        state.pop('running_request', None)
        state.pop('running_generation', None)
        _bound_ordered_preview_cache(state)
    _advance_raster_preparation(state)
    if state.get('raster_running') and not any(
            _is_visible(state, key) for key in state.get('queue', {})):
        return
    refresh_preparation(state)
    for section, request in list(state['queue'].items()):
        if state['wanted'].get(section) != request[0] or not eligible(state, section):
            del state['queue'][section]
    if state.get('running') or not state['queue'] or monotonic() < state.get('retry_after', 0):
        return
    priority = sorted(state['queue'], key=lambda key: not _is_visible(state, key))
    ready = next((section for section in priority
                  if monotonic() >= state.get('ready_after', {}).get(section, 0)), None)
    if ready is None or not _PREVIEW_SLOT.acquire(blocking=False):
        return
    fingerprint, draft, assets, title = state['queue'].pop(ready)
    owner = state.setdefault('owner', uuid4().hex)
    generation = state.get('generations', {}).get(ready, 0)
    def is_current():
        return (state.get('owner') == owner and
                state.get('wanted', {}).get(ready) == fingerprint and
                state.get('generations', {}).get(ready, 0) == generation and
                eligible(state, ready))
    try:
        # When the hidden QA workflow is active, the worker must inherit its
        # physical storage namespace. Ordinary live scheduling is unchanged.
        from app.monthly_report_testing import scope
        if state.get('paged_sources') and ready == 'cover':
            function, arguments = _build_latest_source_cover, (state, owner)
        else:
            function = _build_preview_entry
            arguments = (draft, ready, assets, title, owner, is_current, fingerprint)
        if scope() is not None:
            from contextvars import copy_context
            future = _PREVIEW_WORKER.submit(copy_context().run, function,
                                            *arguments)
        else:
            future = _PREVIEW_WORKER.submit(function, *arguments)
    except Exception:
        _PREVIEW_SLOT.release()
        state['cache'][ready] = {'fingerprint': fingerprint, 'error': 'The preview could not start. Your edits are still here.'}
    else:
        state['running'] = (ready, fingerprint, future)
        state['running_request'] = (fingerprint, draft, assets, title)
        state['running_generation'] = generation


def _ordered_preview_state(prefix):
    st.session_state.pop(prefix + '_section_preview_cache', None)
    state = st.session_state.setdefault(prefix + '_ordered_previews', {
        'wanted': {}, 'queue': {}, 'cache': {}, 'last_good': {}, 'running': None,
    })
    for name in ('visible', 'requests', 'request_generations', 'page_requests', 'ready_after', 'timers', 'last_good'):
        state.setdefault(name, {})
    state.setdefault('owner', uuid4().hex)
    _bound_ordered_preview_cache(state)
    return state


def set_paged_preview_page(prefix, page, *, enabled):
    """Prepare the open editor even when its preview pane is off screen."""
    state = _ordered_preview_state(prefix)
    active = page if enabled and page not in (None, 'sources', 'report_review') else None
    state['paged_mode'] = bool(enabled)
    state['paged_active'] = active
    state['paged_sources'] = bool(enabled and page == 'sources')
    queued = set(state['queue'])
    retired = set()
    if enabled:
        for key in tuple(state['visible']):
            if key != active and state['visible'].get(key):
                state['visible'][key] = False
                state['queue'].pop(key, None)
                retired.add(key)
    refresh_preparation(state)
    retired.update(key for key in queued - set(state['queue']) if not eligible(state, key))
    for key in retired:
        cancel_queued_preview((state['owner'], key))


def _current_entry(state, section):
    entry = state['cache'].get(section)
    if entry and entry.get('fingerprint') == state['wanted'].get(section):
        if entry.get('error') or STORE.available(state['owner'], entry.get('ticket')):
            return entry
        _discard(state, state['cache'].pop(section))
    return None


def _enqueue_visible(state, section):
    if not _is_visible(state, section) or _current_entry(state, section):
        return
    running = state.get('running')
    if (running and running[:2] == (section, state['wanted'].get(section))
            and state.get('running_generation', 0)
                == state.get('generations', {}).get(section, 0)):
        return
    request = state['requests'].get(section)
    if request is not None:
        state['queue'][section] = request


def _pending(state, section):
    return bool(_is_visible(state, section) and (section in state['queue'] or
                state.get('running') and state['running'][0] == section))


def _waiting_for_capacity(state, section):
    """Only the current queued revision may report an admission wait."""
    return (section in state.get('queue', {}) and
            state.get('capacity_waiting', {}).get(section) == (
                state.get('wanted', {}).get(section),
                state.get('generations', {}).get(section, 0)))


def _current_page_request(state, section, ticket=None):
    """Only acknowledge a viewport for this revision AND exact PDF ticket.

    Before the ticket exists the placeholder page-zero request is provisional;
    it must not override a later real ticket's initial content page.
    """
    view = state.get('page_requests', {}).get(section)
    key = ticket.key if ticket is not None else None
    if (isinstance(view, dict) and view.get('generation') == state['wanted'].get(section)
            and view.get('ticket_key') == key):
        return view
    return None


def _viewport_changed(prefix, section, widget_key):
    state = _ordered_preview_state(prefix)
    if section not in state['wanted']:
        return  # A removed pane's late browser event must not revive it.
    if state.get('paged_mode') and state.get('paged_active') != section:
        return  # An unmounted page cannot reclaim the active preview queue.
    value = st.session_state.get(widget_key, {})
    raw = value.get('viewport') if isinstance(value, dict) else None
    view = viewport(raw, state['wanted'].get(section))
    if view is None:
        return
    ticket_key = raw.get('ticketKey')
    if (ticket_key is not None and (type(ticket_key) is not str or len(ticket_key) != 32
            or any(char not in '0123456789abcdef' for char in ticket_key))):
        return
    state['visible'][section] = view['visible']
    state['page_requests'][section] = {
        **view, 'generation': state['wanted'].get(section), 'ticket_key': ticket_key,
    }
    if not view['visible'] and state.get('paged_active') != section:
        state['queue'].pop(section, None)
        cancel_queued_preview((state['owner'], section))
        prior = state.setdefault('last_good', {}).pop(section, {})
        _discard(state, prior)
    else:
        _enqueue_visible(state, section)
    refresh_preparation(state)


def _poll_changed(prefix, section, widget_key):
    """The view asks its own fragment to inspect the existing bounded job."""
    state = _ordered_preview_state(prefix)
    value = st.session_state.get(widget_key, {})
    poll = value.get("poll") if isinstance(value, dict) else None
    if (not isinstance(poll, dict) or poll.get("generation") != state["wanted"].get(section)
            or type(poll.get("sequence")) is not int or poll["sequence"] < 1):
        return
    # No work or content mutation belongs in this callback. The following
    # fragment run checks visibility, generation and existing queue admission.


def _retry_preview(prefix, section):
    state = _ordered_preview_state(prefix)
    _discard(state, state["cache"].pop(section, {}))
    state["ready_after"][section] = 0
    _enqueue_visible(state, section)


def _preview_status(*, pending=False, pages=0, stale=False, failed=False, capacity_wait=False):
    """One state per pane; a stale last-good image must never look current."""
    if failed:
        return "Preview unavailable — retry"
    if stale:
        if pending and capacity_wait:
            return "Showing older preview — latest changes not shown · Waiting for capacity"
        return ("Showing older preview — latest changes not shown · Updating…"
                if pending else
                "Showing older preview — latest changes not shown · Retry preview")
    if pages:
        return f"Current · {pages} page" + ("s" if pages != 1 else "")
    if pending and capacity_wait:
        return "Waiting for capacity — retrying automatically"
    return "Updating preview…" if pending else ""


def _scoped_callback(callback, *args):
    # Streamlit invokes widget callbacks before the fragment body. Bind its
    # namespace here as well, before any cache lookup, queue change or retry.
    from app.monthly_report_testing import capture_namespace, scope
    captured = capture_namespace()

    def run():
        with captured():
            if scope() is not None:
                from app.memory import _data_dir
                _data_dir()  # Reject a reset lease before mutating view/job state.
            return callback(*args)

    return run


def _retire_incident_section_ticket(state, section):
    """Remove affected bytes and queued work before showing a blocked pane."""
    for field in ('cache', 'last_good'):
        _discard(state, state.get(field, {}).pop(section, {}))
    for field in ('wanted', 'queue', 'requests', 'request_generations', 'page_requests',
                  'ready_after', 'capacity_waiting'):
        state.get(field, {}).pop(section, None)
    cancel_queued_preview((state['owner'], section))


def _incident_fragment_scope(state, section):
    # The request may outlive the main app rerun. Guard at the same place
    # that serializes raster pages, including already-prepared cache hits.
    request = state.get('requests', {}).get(section)
    fingerprint = state.get('wanted', {}).get(section)
    generation = state.get('generations', {}).get(section)
    current_scope = (request[1] if request and request[0] == fingerprint
                     and generation == state.get('request_generations', {}).get(section)
                     else None)
    entry = state.get('cache', {}).get(section, {})
    if entry.get('requires_incident_originals') or entry.get('incident_source_scope') is not None:
        from app.monthly_report_source_scope import INCIDENT_EXCERPT_STALE, has_incident_excerpt
        # The exact request already owns the immutable scoped draft. Store
        # only a flag beside the ticket so large source metadata cannot evict
        # a valid preview. No matching, incident-bearing request means no paint.
        if entry.get('fingerprint') != fingerprint or not has_incident_excerpt(current_scope):
            raise ValueError(INCIDENT_EXCERPT_STALE)
    return current_scope


def _capital_fragment_scope(state, section):
    from app.monthly_report_capital_replacement import has_bound_replacement
    request = state.get('requests', {}).get(section)
    fingerprint = state.get('wanted', {}).get(section)
    generation = state.get('generations', {}).get(section)
    current = (request[1] if request and request[0] == fingerprint
               and generation == state.get('request_generations', {}).get(section)
               else None)
    entry = state.get('cache', {}).get(section, {})
    if (entry.get('requires_capital_originals') or entry.get('capital_source_scope') is not None):
        if entry.get('fingerprint') != fingerprint or not has_bound_replacement(current):
            raise ValueError('A reviewed replacement source or preview request changed. '
                             'Review that asset again before creating files.')
    return current


def _retire_capital_on_preview_error(state, draft, section):
    from app.monthly_report_capital_replacement import has_bound_replacement
    try:
        scope, _ = _section_scope(draft, section)
    except Exception:
        try:
            scope = _capital_fragment_scope(state, section)
        except ValueError:
            _retire_incident_section_ticket(state, section)
            return
    if has_bound_replacement(scope):
        _retire_incident_section_ticket(state, section)


def _render_ordered_preview(section_key, prefix, title):
    state = _ordered_preview_state(prefix)
    from app.monthly_report_source_scope import INCIDENT_EXCERPT_STALE, has_incident_excerpt, verify_incident_originals
    from app.monthly_report_capital_replacement import has_bound_replacement, verify_originals as verify_capital_sources
    source_error = ''
    try:
        incident_scope = _incident_fragment_scope(state, section_key)
        if has_incident_excerpt(incident_scope):
            verify_incident_originals(incident_scope)
    except (ValueError, OSError):
        _retire_incident_section_ticket(state, section_key)
        source_error = INCIDENT_EXCERPT_STALE
    if not source_error:
        try:
            capital_scope = _capital_fragment_scope(state, section_key)
            if has_bound_replacement(capital_scope):
                verify_capital_sources(capital_scope)
        except (ValueError, OSError) as exc:
            _retire_incident_section_ticket(state, section_key)
            source_error = str(exc)
    if not source_error:
        _enqueue_visible(state, section_key)
        _advance_preview_queue(state)
        # Queue advancement may adopt a ticket after the original checks.
        adopted = state['cache'].get(section_key, {})
        try:
            if adopted.get('requires_incident_originals') or adopted.get('incident_source_scope') is not None:
                _incident_fragment_scope(state, section_key)
        except ValueError:
            _retire_incident_section_ticket(state, section_key)
            source_error = INCIDENT_EXCERPT_STALE
        if not source_error and (adopted.get('requires_capital_originals') or adopted.get('capital_source_scope') is not None):
            try:
                _capital_fragment_scope(state, section_key)
            except ValueError as exc:
                _retire_incident_section_ticket(state, section_key)
                source_error = str(exc)
    pending = not source_error and _pending(state, section_key)
    capacity_wait = pending and _waiting_for_capacity(state, section_key)
    entry = None if source_error else _current_entry(state, section_key)
    # The containing section and workspace reference already name this pane.
    # Keep its current/updating state in the viewer instead of adding another
    # repeated heading/caption and reducing the usable tabletop page area.
    images, ticket = (), None
    stale = False
    error = source_error
    status = _preview_status(pending=pending, capacity_wait=capacity_wait)
    if entry and entry.get('error'):
        error = entry['error']
    if entry and not entry.get('error'):
        ticket = entry['ticket']
        status = _preview_status(pages=ticket.pages)
    elif not source_error and state['visible'].get(section_key):
        older = state.setdefault('last_good', {}).get(section_key)
        if older and STORE.available(state['owner'], older.get('ticket')):
            ticket = older['ticket']
            stale = True
            status = _preview_status(pending=pending, stale=True, capacity_wait=capacity_wait)
        elif older:
            _discard(state, state['last_good'].pop(section_key))

    # The selected paged editor is active even when its preview lies below
    # the viewport. Deliver its first page ahead of the user's scroll; other
    # offscreen sections remain on the bounded background-preparation path.
    if ticket and (state['visible'].get(section_key)
                   or state.get('paged_active') == section_key):
        # A new ticket starts at its content page, not an unrelated divider.
        # Ignore old revision viewports until the browser requests this one.
        view = _current_page_request(state, section_key, ticket) or {
            'pages': (ticket.initial_page,), 'dpi': 120,
        }
        indexes = tuple(index for index in view['pages'] if index < ticket.pages) or (ticket.initial_page,)
        try:
            raster = STORE.pages(state['owner'], ticket, indexes, dpi=view['dpi'])
        except (ValueError, OSError):
            # A page decode/size failure must not claim a current image exists.
            # It stays recoverable through the same explicit Retry path as a
            # failed conversion, without automatically looping expensive work.
            if stale:
                _discard(state, state['last_good'].pop(section_key, {}))
                stale = False  # An evicted prior image is no longer on screen.
                status = _preview_status(pending=pending)
            else:
                _discard(state, state['cache'].pop(section_key, {}))
                error = ('The requested preview page could not be displayed. '
                         'Reduce large images or retry the preview.')
                state['cache'][section_key] = {
                    'fingerprint': state['wanted'].get(section_key), 'error': error,
                }
            ticket = None
        else:
            if raster:
                try:
                    incident_scope = _incident_fragment_scope(state, section_key)
                    if has_incident_excerpt(incident_scope):
                        verify_incident_originals(incident_scope)
                except (ValueError, OSError):
                    _retire_incident_section_ticket(state, section_key)
                    ticket = None
                    source_error = error = INCIDENT_EXCERPT_STALE
                    pending = False
                if ticket:
                    try:
                        capital_scope = _capital_fragment_scope(state, section_key)
                        if has_bound_replacement(capital_scope):
                            verify_capital_sources(capital_scope)
                    except (ValueError, OSError) as exc:
                        _retire_incident_section_ticket(state, section_key)
                        ticket = None
                        source_error = error = str(exc)
                        pending = False
                if ticket:
                    images = raster
            else:
                # STORE.available and STORE.pages are separate acquisitions.
                # Another visitor or a cache expiry may evict the PDF between
                # them. Previously this left a "Current · N pages" success
                # label above blank placeholders until some unrelated rerun.
                if stale:
                    _discard(state, state['last_good'].pop(section_key, {}))
                    stale = False  # Missing bytes cannot be called an older image.
                else:
                    _discard(state, state['cache'].pop(section_key, {}))
                    _enqueue_visible(state, section_key)
                    _advance_preview_queue(state)
                    pending = _pending(state, section_key)
                ticket = None
                status = _preview_status(pending=pending)
                if not pending:
                    error = ('The cached preview expired before pages could be '
                             'displayed. Retry the preview.')
    # Keep the reserved viewer at one fragment delta path. Inserting an error
    # and Retry before it replaced its native slot while the fragment streamed,
    # briefly collapsing a preceding section underneath a navigation action.
    # Only this stable message container's children change; no scroll is restored.
    with st.container(key=prefix + '_ordered_preview_messages_' + section_key):
        if error:
            if not stale:
                status = _preview_status(failed=True)
            st.warning(error)
            if not source_error:
                st.button('Retry preview', key=prefix + '_ordered_retry_' + section_key,
                          on_click=_scoped_callback(_retry_preview, prefix, section_key))
    widget_key = prefix + '_preview_surface_' + section_key
    # A capacity count reports waiting work, never an unverified completion.
    if pending:
        depth = queue_state()['depth']
        if depth:
            status += f' · {depth} report job' + ('s' if depth != 1 else '') + ' waiting'
    render_view(key=widget_key, view_scope=state['owner'] + '|' + widget_key, generation=state['wanted'].get(section_key, ''), title=title,
                ticket=ticket, images=images, status=status, stale=stale,
                acknowledged_viewport=_current_page_request(state, section_key, ticket),
                pending=pending,
                background_pending=_background_preparation_pending(state, section_key),
                active_for_preparation=state.get('paged_active') == section_key,
                paged_owner=section_key if state.get('paged_mode') else None,
                on_poll=_scoped_callback(_poll_changed, prefix, section_key, widget_key),
                on_change=_scoped_callback(_viewport_changed, prefix, section_key, widget_key))


def _request_scope(draft, section_key, assets):
    """Do not pin unrelated uploads or complete source packets in queued work."""
    from dataclasses import replace
    from app.monthly_report_model import used_asset_references
    scope, _ = _section_scope(draft, section_key)
    references = {ref for block in scope.blocks for ref in (
        *block.references, *(table.reference for table in block.extra_tables),
        *(ref for paragraph in block.ai_paragraphs for ref in paragraph.references))}
    references.update(ref for item in scope.follow_ups for ref in item.references)
    fact_ids = {fact for block in scope.blocks for paragraph in block.ai_paragraphs for fact in paragraph.fact_ids}
    sources = tuple(source for source in scope.sources if any(
        ref == source.id or ref.startswith(source.id + ':') for ref in references)
        or any(fact.id in fact_ids for fact in source.facts))
    scope = replace(scope, sources=sources)
    used = used_asset_references(scope)
    return scope, {ref: assets[ref] for ref in used if ref in assets}


def _register_preview_request(state, section_key, fingerprint, draft, assets, title):
    """Admit one immutable request incarnation, including ABA re-selection.

    This runs before asynchronous scheduling, not inside a worker. It also
    decides whether a prior ticket is safe to show as an explicitly stale
    text-edit preview or must vanish after a source revision changes.
    """
    prior = state['wanted'].get(section_key)
    if prior == fingerprint:
        state.setdefault('request_generations', {}).setdefault(
            section_key, state.get('generations', {}).get(section_key, 0))
        return
    # A revised request supersedes this pane's queued (not yet running) render.
    state.get('capacity_waiting', {}).pop(section_key, None)
    cancel_queued_preview((state['owner'], section_key))
    source_revision = source_revision_identity(draft)
    old_revision = state.setdefault('source_revisions', {}).get(section_key)
    state['source_revisions'][section_key] = source_revision
    state['generation_sequence'] = state.get('generation_sequence', 0) + 1
    state.setdefault('generations', {})[section_key] = state['generation_sequence']
    state['wanted'][section_key] = fingerprint
    previous = state['cache'].pop(section_key, {})
    if prior is not None and old_revision != source_revision:
        _discard(state, previous)
        _discard(state, state.setdefault('last_good', {}).pop(section_key, {}))
    else:
        _remember_previous_preview(state, section_key, previous)
    state['queue'].pop(section_key, None)
    scope, needed_assets = _request_scope(draft, section_key, assets)
    state['requests'][section_key] = (fingerprint, scope, needed_assets, title)
    state.setdefault('request_generations', {})[section_key] = state['generations'][section_key]
    state['ready_after'][section_key] = monotonic() + DEBOUNCE_SECONDS if prior else 0


def _preview_order(draft):
    """Match the generic output plan without changing the section editor."""
    from app.monthly_report_designs import _digest
    from app.monthly_report_docx import _proposal_has_printable_content
    sections = tuple(section for section in draft.sections if section.included)
    proposal = next((section for section in sections if section.key == 'proposals'), None)
    if proposal is not None and not _proposal_has_printable_content(draft, proposal):
        try:
            # The worker independently validates the design; do not hash its
            # original bytes on every editor rerun merely to order previews.
            generic = not _digest(draft.profile)
        except (OSError, ValueError):
            # The existing preview/preflight path reports an unavailable design.
            generic = False
        if generic:
            sections = tuple(section for section in sections if section.key != 'proposals')
    return ('cover',) + tuple(section.key for section in sections if section.included)


def render_ordered_section_preview(draft, section_key, assets, prefix):
    title = 'Cover' if section_key == 'cover' else next(
        (section.title for section in draft.sections if section.key == section_key), 'Report section')
    state = _ordered_preview_state(prefix)
    identity = (draft.profile.contract, draft.profile.key,
                tuple(f.key for f in draft.profile.facilities),
                draft.period.key, draft.profile.template)
    _reset_report_preview_identity(state, identity)
    try:
        order = _preview_order(draft)
        _sync_preview_order(state, order)
        if section_key not in order:
            st.info('This section has no content to include in the report yet.')
            return None
        fingerprint = section_preview_fingerprint(draft, section_key)
    except Exception:
        _retire_capital_on_preview_error(state, draft, section_key)
        st.warning('The section preview is unavailable. Your edits are still here.')
        return None
    _register_preview_request(state, section_key, fingerprint, draft, assets, title)
    refresh_preparation(state)
    _enqueue_visible(state, section_key)
    _advance_preview_queue(state)
    # Component polling reruns only its preview fragment while visible and
    # pending. Timer transitions must never interrupt the full ordered editor.
    # Preview fragment reruns may execute independently of the
    # enclosing full-script context. Carry the server-selected namespace into
    # that callback as well as into its asynchronous worker.
    from app.monthly_report_testing import scope
    if scope() is not None:
        from app.monthly_report_testing import capture_namespace
        captured = capture_namespace()

        def scoped_fragment(section_key, prefix, title):
            with captured():
                return _render_ordered_preview(section_key, prefix, title)

        st.fragment(scoped_fragment)(section_key, prefix, title)
    else:
        st.fragment(_render_ordered_preview)(section_key, prefix, title)
    return None


def reconcile_preview_requests(draft, assets, prefix):
    """Re-register preview requests against a draft whose inclusion changed.

    A section-inclusion toggle renumbers every following section without
    editing its content. Bodies rendered before the deferred apply
    registered their requests under the old numbering, and preview
    fragments only consume stored requests, so polling alone can never
    correct the mismatch — an unchanged section would keep previewing
    its old number. Re-registering is idempotent: unchanged fingerprints
    return early, renumbered sections supersede their stale request, and
    each mounted fragment picks the new request up on its next poll.
    """
    state = _ordered_preview_state(prefix)
    identity = (draft.profile.contract, draft.profile.key,
                tuple(f.key for f in draft.profile.facilities),
                draft.period.key, draft.profile.template)
    _reset_report_preview_identity(state, identity)
    order = _preview_order(draft)
    _sync_preview_order(state, order)
    for section in draft.sections:
        if section.key not in order:
            continue
        try:
            fingerprint = section_preview_fingerprint(draft, section.key)
        except Exception:
            _retire_capital_on_preview_error(state, draft, section.key)
            continue
        _register_preview_request(state, section.key, fingerprint, draft, assets, section.title)
    refresh_preparation(state)
    _advance_preview_queue(state)


def render_section_preview(draft, section_key, assets, prefix, *, deferred=False):
    # Legacy single-section callers use the same scheduler, not a second
    # synchronous converter/cache that bypasses the resource limits.
    return render_ordered_section_preview(draft, section_key, assets, prefix)
