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


def generate_reviewed(draft, uploads, *, acknowledged_fingerprint='', reference_assets=(),
                      page_destinations=()):
    """Produce real downloads for a reviewed, built-in staged draft.

    The caller must supply a draft that passed its ordinary reporting scope
    and content review. Reparse the selected originals in fresh scratch rather
    than accepting a path/digest or reading a shared copy. Reviewed metadata
    can change a label or route, never the extracted native evidence.
    """
    from dataclasses import replace
    from app import monthly_report_library as library
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_docx import generate_report
    from app.monthly_report_model import used_asset_references, used_block_keys
    from app.monthly_report_sources import prepare_pages
    from app.monthly_report_streamed_upload import ingest_uploaded_selection

    if (not draft.prepared_by.strip() or not draft.profile.facilities
            or not draft.profile.template.startswith(BUILTIN_PREFIX)):
        raise ValueError('Select a built-in design and review the sites and preparer for this private build.')
    page_destinations = tuple(page_destinations)
    active_slots = used_block_keys(draft)
    if any(len(destination) not in (2, 3) or destination[1] not in active_slots
           for destination in page_destinations):
        raise ValueError('Include each selected destination in the private report before output.')
    with temporary_library():
        extracted, _, receipts = ingest_uploaded_selection(draft.profile, uploads)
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
                blocks[block.key] = merge_blocks(blocks[block.key], block) if block.key in blocks else block
            current = replace(draft, blocks=tuple(blocks.values()))
        assets = dict(reference_assets)
        for reference in used_asset_references(current).intersection(assets):
            _, ext = reference.rsplit('.', 1)
            if library.asset_reference(assets[reference], ext) != reference:
                raise ValueError('A reviewed report image changed. Review the private draft again.')

        def load(ref):
            return assets[ref] if ref in assets else library.read_asset(draft.profile.contract, draft.profile.key, ref)

        # No process-global final-PDF reuse owner is set for this disposable job.
        return generate_report(current, acknowledged_fingerprint=acknowledged_fingerprint, asset_loader=load)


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
