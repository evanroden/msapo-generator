"""Disposable storage for an explicitly selected private report build.

Only server code can open the operation. It does not change permissions or
make a visitor a report editor; the caller still owns its ordinary access and
approval gates. No scratch path, published report, or recovery record survives
this synchronous operation.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import get_ident


@dataclass
class _Operation:
    root: Path
    thread: int
    active: bool = True


_CURRENT = ContextVar('private_monthly_build', default=None)


def current_root():
    operation = _CURRENT.get()
    if operation is None:
        return None
    # A copied context must fail closed, not silently return to shared storage.
    if not operation.active or operation.thread != get_ident():
        raise ValueError('The private report build is no longer active.')
    return operation.root


@contextmanager
def temporary_library():
    """Create a new physical root; never accept a caller-supplied data path."""
    if _CURRENT.get() is not None:
        raise ValueError('Another private build operation is active.')
    from app.monthly_report_testing import scope
    if scope() is not None:
        raise ValueError('Private builds do not use the testing library.')
    with TemporaryDirectory(prefix='msapo-private-build-') as directory:
        operation = _Operation(Path(directory).resolve(), get_ident())
        token = _CURRENT.set(operation)
        try:
            yield
        finally:
            operation.active = False
            _CURRENT.reset(token)


def inspect_sources(profile, uploads):
    """Return normal extraction/review evidence; retain no originals on disk."""
    from app.monthly_report_streamed_upload import ingest_uploaded_selection
    with temporary_library():
        return ingest_uploaded_selection(profile, uploads)


@dataclass(frozen=True)
class _ReviewedIntake:
    profile: object
    contents: tuple
    messages: tuple
    receipts: tuple


def read_reviewed_intake(profile, uploads):
    """Keep only this session's immutable extraction, not a shared parse cache."""
    return _ReviewedIntake(profile, *inspect_sources(profile, uploads))


def _read_current_evidence(profile, uploads, intake):
    from app.monthly_report_streamed_upload import ingest_uploaded_selection
    if intake is None:
        return ingest_uploaded_selection(profile, uploads)
    if type(intake) is not _ReviewedIntake or intake.profile != profile:
        raise ValueError('This private source review belongs to a different report.')
    if any(state == 'rejected' for _, state, _ in intake.receipts):
        raise ValueError('One or more reviewed files were rejected. Read the current files again.')
    # Duplicate and email-attachment inventories use the ordinary bounded
    # parser. Simple originals need only a fresh byte match, not a second or
    # third extraction of a large PDF batch to check the exact same contents.
    if (len(intake.contents) != len(uploads)
            or any(c.source.attachment_parent_sha256 for c in intake.contents)
            or any(state != 'accepted' for _, state, _ in intake.receipts)):
        return ingest_uploaded_selection(profile, uploads)
    from app.monthly_report_sources import _path, file_size_limit
    from app.monthly_report_streamed_upload import publish_staged_original, stage_upload
    pending = {(c.source.filename, c.source.sha256): c.source for c in intake.contents}
    for upload in uploads:
        filename = Path(upload.name.replace('\\', '/')).name
        suffix = Path(filename).suffix.casefold()
        with stage_upload(upload, file_size_limit(suffix)) as staged:
            source = pending.pop((filename, staged.sha256), None)
            if source is None or source.suffix != suffix:
                raise ValueError('The current source files differ from the reviewed files. Read the private source list again.')
            publish_staged_original(_path(profile, source.sha256, source.suffix), staged)
    if pending:
        raise ValueError('The current source files differ from the reviewed files. Read the private source list again.')
    return intake.contents, intake.messages, intake.receipts


@contextmanager
def _prepared_inputs(draft, uploads, *, reference_assets=(), page_destinations=(), intake=None):
    """Construct one exact temporary candidate from reviewed staged inputs.

    The caller must supply a draft that passed its ordinary reporting scope
    and content review. Verify the original bytes in fresh scratch rather than
    accepting a path/digest or reading a shared copy. Reviewed metadata
    can change a label or route, never the extracted native evidence.
    """
    from dataclasses import replace
    from app import monthly_report_library as library
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_model import used_asset_references, used_block_keys
    from app.monthly_report_sources import prepare_pages

    if (not draft.prepared_by.strip() or not draft.profile.facilities
            or not draft.profile.template.startswith(BUILTIN_PREFIX)):
        raise ValueError('Select a built-in design and review the sites and preparer for this private build.')
    page_destinations = tuple(page_destinations)
    active_slots = used_block_keys(draft)
    if any(len(destination) not in (2, 3) or destination[1] not in active_slots
           for destination in page_destinations):
        raise ValueError('Include each selected destination in the private report before output.')
    with temporary_library():
        extracted, _, receipts = _read_current_evidence(draft.profile, uploads, intake)
        if any(state == 'rejected' for _, state, _ in receipts):
            raise ValueError('One or more current files could not be read. Review the private source list again.')
        originals = {c.source.id: c for c in extracted}
        reviewed = {s.id: s for s in draft.sources}
        if (originals.keys() != reviewed.keys() or len(reviewed) != len(draft.sources)
                or any(_native_evidence(originals[key].source) != _native_evidence(source)
                       for key, source in reviewed.items())):
            raise ValueError('The current source files differ from the reviewed files. Review the private source list again.')
        current = draft
        if page_destinations:
            reviewed_contents = tuple(replace(c, source=reviewed[c.source.id]) for c in extracted)
            inserted = prepare_pages(draft.profile, reviewed_contents, tuple(page_destinations))
            from app.monthly_report_setup import merge_blocks
            blocks = {b.key: b for b in draft.blocks}
            for block in inserted:
                block = _stable_prepared_occurrences(block, draft.fingerprint)
                blocks[block.key] = merge_blocks(blocks[block.key], block) if block.key in blocks else block
            current = replace(draft, blocks=tuple(blocks.values()))
        from app.monthly_report_text_cleanup import clean_draft
        from app.monthly_report_asset_site_scope import scope_asset_tables_to_report
        before_scope = clean_draft(current)[0]
        current = scope_asset_tables_to_report(before_scope)
        assets = dict(reference_assets)
        for reference in used_asset_references(current).intersection(assets):
            _, ext = reference.rsplit('.', 1)
            if library.asset_reference(assets[reference], ext) != reference:
                raise ValueError('A reviewed report image changed. Review the private draft again.')

        def load(ref):
            return assets[ref] if ref in assets else library.read_asset(draft.profile.contract, draft.profile.key, ref)

        yield current, load, before_scope

def review_prepared(draft, uploads, *, reference_assets=(), page_destinations=(), intake=None):
    """Expose exact output checks without keeping a writable candidate alive."""
    from app.monthly_report_checks import preflight
    with _prepared_inputs(draft, uploads, reference_assets=reference_assets,
                          page_destinations=page_destinations, intake=intake) as (current, _, before_scope):
        checks = list(preflight(before_scope))
        for check in preflight(current):
            if check not in checks:
                checks.append(check)
        return current.fingerprint, tuple(checks)


def generate_reviewed(draft, uploads, *, acknowledged_fingerprint='', expected_fingerprint='',
                      reference_assets=(), page_destinations=(), intake=None):
    """Regenerate the exact reviewed candidate; no shared or global cached output."""
    from app.monthly_report_checks import preflight
    from app.monthly_report_docx import generate_report
    with _prepared_inputs(draft, uploads, reference_assets=reference_assets,
                          page_destinations=page_destinations, intake=intake) as (current, load, before_scope):
        blockers = [check.message for check in preflight(before_scope) if check.blocking]
        if blockers:
            raise ValueError(' '.join(blockers))
        if expected_fingerprint and current.fingerprint != expected_fingerprint:
            raise ValueError('The private draft changed after review. Check the current files before creating Word and PDF.')
        return generate_report(current, acknowledged_fingerprint=acknowledged_fingerprint, asset_loader=load)


def _stable_prepared_occurrences(block, draft_fingerprint):
    """Rebuilding the same reviewed action must not make a different candidate."""
    from dataclasses import replace
    from hashlib import sha256
    from app.monthly_report_asset_instances import asset_instances, with_asset_instances
    from app.monthly_report_asset_review import approve_all_assets
    items = tuple(replace(item, key=sha256(repr((draft_fingerprint, block.key, index, item.asset,
                                                item.references, item.source_caption)).encode()).hexdigest())
                  for index, item in enumerate(asset_instances(block)))
    return approve_all_assets(with_asset_instances(block, items))


def _native_evidence(source):
    return (source.id, source.sha256, source.filename, source.suffix, source.page_texts,
            source.pdf_text_blocks, source.attachment_parent_sha256, source.attachment_index)


def starting_draft(path, inspection, profile, period, prepared_by, plans, *,
                   source_period, source_view=None, cover_choice_explicit=False):
    """Build from the live starting-report review, never from a shared draft.

    Month and content plans are caller-confirmed. The normal builder verifies
    the mapping, scoped decisions and artwork review, and the period projection
    keeps previously completed dated activity out of the new month.
    """
    from hashlib import file_digest
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_import import MAX_DOCX_BYTES, imported_draft
    from app.monthly_report_period_roll import merge_period_checked_import
    from app.monthly_report_start_import import build_starting_import

    if (not prepared_by.strip() or not profile.facilities
            or not profile.template.startswith(BUILTIN_PREFIX)):
        raise ValueError('Review the sites, month and built-in design before creating a private draft.')
    path = Path(path)
    if not 0 < path.stat().st_size <= MAX_DOCX_BYTES:
        raise ValueError('The staged starting report exceeds its upload limit.')
    with temporary_library():
        with path.open('rb') as original:
            if file_digest(original, 'sha256').hexdigest() != inspection.sha256:
                raise ValueError('The starting report changed. Analyze the current upload again.')
        mapped, _ = build_starting_import(path, inspection, tuple(plans), source_view=source_view,
                                          profile=profile, period=period)
        draft = imported_draft(profile, period, prepared_by, mapped)
        projected = merge_period_checked_import(None, draft, None, source_period=source_period,
                                                verified=False, cover_choice_explicit=cover_choice_explicit)
        with path.open('rb') as original:
            if file_digest(original, 'sha256').hexdigest() != inspection.sha256:
                raise ValueError('The starting report changed while mapping it. Analyze the current upload again.')
        return projected, mapped.assets


def private_chart_candidate(sections, plans, inspection):
    """Offer one reviewed contact diagram, never a guessed replacement chart."""
    section = next((s for s in sections if s.key == 'organization'), None)
    plan = next((p for p in plans if p.get('key') == 'organization'), None)
    if (section is None or plan is None or plan.get('omit') or not plan.get('approved')
            or plan.get('source_sha256') != inspection.sha256):
        return None
    destinations = plan.get('destinations', {})
    selected = set(plan.get('selected', ()))
    if (any(destinations.get(identity) == 'org_chart' for identity in selected)
            or any(entry[0] == 'org_chart' for key in ('new_assets', 'preserved_assets')
                   for entry in plan.get(key, ()))):
        return None
    matches = [item for item in section.items if item.kind == 'image' and item.id in selected
               and destinations.get(item.id) == 'contact_matrix']
    return matches[0] if len(matches) == 1 else None


def private_chart_assignment(sections, plans, inspection, choice):
    """Move the exact approved diagram, without changing shared plans or contact tables."""
    item = private_chart_candidate(sections, plans, inspection)
    if item is None or choice != (inspection.sha256, item.id):
        raise ValueError('The organization picture changed. Review the current picture before using it.')
    return tuple(dict(plan, destinations={**plan['destinations'], item.id: 'org_chart'})
                 if plan.get('key') == 'organization' else plan for plan in plans)


def builtin_plans(sections, plans, inspection, relation, *, source_view=None):
    """Adapt only design furniture for a built-in copy of the exact reviewed content."""
    from app.monthly_report_native_art_review import native_cover_furniture_ids
    from app.monthly_report_start_import import cover_photo_choice_pending

    if relation not in ('same', 'subset'):
        return None
    result = []
    for section in sections:
        plan = plans.get(section.key)
        if not plan or plan.get('source_sha256') != inspection.sha256:
            return None
        if section.key != 'cover':
            if not plan.get('approved') or plan.get('questions'):
                return None
            result.append(plan)
            continue
        # Only the cover photo carries across. Built-in formatting cannot
        # approve, inherit, or publish rejected native art, logos or footers.
        # Still require this exact review's current photo or No-photo choice.
        design_only = ('Other cover artwork has no confirmed photograph or logo role.',
                       'A Word diagram or image in this section needs preservation.')
        questions = plan.get('questions') or ()
        if any(not message.startswith(design_only) for message in questions):
            return None
        if any(plan.get(key) for key in ('content_role_required', 'table_role_required')):
            return None
        furniture = native_cover_furniture_ids(inspection.items) if source_view is not None else ()
        if cover_photo_choice_pending(section.items, plan, native_furniture_ids=furniture):
            return None
        selected = tuple(item for item in plan.get('selected', ())
                         if plan.get('destinations', {}).get(item) == 'cover_photo')
        # Deliberate replacement in this scoped review remains allowed but a
        # previously accepted whole-page/native asset cannot stand in for it.
        additions = tuple(item for item in plan.get('new_assets', ()) if item[0] == 'cover_photo')
        if plan.get('omit'):
            selected, additions = (), ()
        # Same left-behind contract as a content-only import: the built-in
        # design and library logos supply the cover; other source artwork
        # stays in the original file and is never guessed or dropped silently.
        clean = dict(plan, selected=selected, destinations=dict.fromkeys(selected, 'cover_photo'),
                     new_assets=additions, preserved_assets=(), questions=(), approved=True,
                     texts={}, tables={}, cover_art_left_behind=True)
        clean.pop('native_art_review', None)
        result.append(clean)
    return tuple(result)
