"""Explicit whole-PDF inclusion using the existing source/page policy."""

from dataclasses import dataclass, replace
import hashlib
from itertools import groupby

from app.monthly_report_content_policy import (
    OVERRIDABLE_PAGE_KINDS, contains_price, page_fingerprint, source_page_status,
)
from app.monthly_report_section_uploads import included_pages, prepare_section_pages
from app import monthly_report_sources as sources


@dataclass(frozen=True)
class BatchPageDecision:
    """One page the batch cannot include on the whole-file confirmation."""

    number: int
    kind: str
    reason: str


@dataclass(frozen=True)
class BatchPlan:
    """How one PDF's pages divide for batch inclusion (#450).

    ``ready`` pages include on the whole-file confirmation. ``decisions``
    need an explicit visual review of the shown pages before they may join
    (unreadable pages, and the deliberate-include kinds). ``blocked`` pages
    can never join through the batch (pricing, another site's label, a service
    date in another month); they are named, never silently dropped.
    """

    ready: tuple[int, ...]
    decisions: tuple[BatchPageDecision, ...]
    blocked: tuple[BatchPageDecision, ...]
    already_included: bool = False

    @property
    def decision_numbers(self) -> tuple[int, ...]:
        return tuple(item.number for item in self.decisions)


def _captions(source):
    saved = dict(source.captions)
    return tuple((number, saved.get(number, f"{source.filename} · page/item {number}"))
                 for number in range(1, len(source.page_texts) + 1))


def _named_pages(numbers):
    """"Page 4", or "Pages 1–3, 7" for several."""
    runs = [[number for _, number in run] for _, run in groupby(enumerate(numbers), lambda item: item[1] - item[0])]
    names = ", ".join(str(run[0]) if len(run) == 1 else f"{run[0]}–{run[-1]}" for run in runs)
    return ("Page " if len(numbers) == 1 else "Pages ") + names


def _destination_label(destination):
    labels = {"mbcx_report": "MBCx", "utility_analysis": "Monthly Scorecards"}
    if destination not in labels:
        raise ValueError("Choose MBCx or Monthly Scorecards for complete PDF inclusion.")
    return labels[destination]


def _batch_source_fingerprint(source):
    # Missing default captions and the same defaults materialized by the source
    # manager mean the same reviewed document. Deliberate blanks/edits differ.
    captions = dict(_captions(source))
    captions.update(dict(source.captions))
    return replace(source, captions=tuple(sorted(captions.items()))).fingerprint


def batch_pdf_plan(content, blocks, *, destination="mbcx_report", profile=None, period=None):
    """Divide a fresh PDF's pages for batch inclusion, or explain refusal.

    This shortcut never restores a previous page decision or partial
    selection. Existing individual-page controls remain authoritative for
    files with saved decisions. A page is ``ready`` only when its readable
    text is technical and its caption carries no pricing; unreadable and
    deliberate-include pages become explicit decisions, and pricing,
    out-of-scope-site or other-month pages are blocked by name.
    """
    label = _destination_label(destination)
    source = content.source
    if source.suffix != ".pdf" or not source.page_texts:
        raise ValueError("Choose a PDF containing report pages.")
    block = blocks.get(destination)
    if block is not None and block.source == "Omit":
        raise ValueError(f"{label} pages are left out. Include the section before adding a PDF.")
    pages = tuple(range(1, len(source.page_texts) + 1))
    owners = included_pages(blocks)
    owned = {number: owners.get((source.id, number), set()) for number in pages}
    if any(destinations - {destination} for destinations in owned.values()):
        raise ValueError("This PDF already has pages in another section. Use its existing section to change them.")
    if all(destination in destinations for destinations in owned.values()):
        return BatchPlan((), (), (), already_included=True)
    if (any(owned.values()) or source.client_page_reviews or source.client_page_exclusions):
        raise ValueError("This PDF has saved page decisions. Use Review individual pages to keep or change that selection.")
    from app.monthly_report_source_details import page_service_period_conflict
    from app.monthly_report_source_scope import page_site_conflicts
    ready, decisions, blocked = [], [], []
    for number, caption in _captions(source):
        text = source.page_texts[number - 1]
        kind, reason = source_page_status(source, number)
        # A vision-required page has no verified readable technical content.
        # A whole-file click must not silently approve a scanned-only page
        # whose image could contain pricing, signatures, or an unrelated site;
        # such pages become decisions needing visual-review attestation.
        if kind == "pricing" or contains_price(caption):
            detail = "The page caption contains pricing." if contains_price(caption) else reason
            blocked.append(BatchPageDecision(number, "pricing", detail))
        elif page_site_conflicts(text, profile):
            blocked.append(BatchPageDecision(
                number, "site", "Names a site outside this report"))
        elif page_service_period_conflict(text, period, destination):
            blocked.append(BatchPageDecision(
                number, "period", f"The service date is not in {period.label}"))
        elif kind == "technical":
            ready.append(number)
        else:
            decisions.append(BatchPageDecision(number, kind, reason))
    # The partial, explicitly reviewed batch is an MBCx workflow. The shared
    # Scorecards shortcut retains its all-or-nothing page policy.
    if destination == "utility_analysis" and (decisions or blocked):
        item = min((*decisions, *blocked), key=lambda entry: entry.number)
        raise ValueError(f"The complete PDF cannot be added: page {item.number}. {item.reason}. Review individual pages to choose a smaller selection.")
    return BatchPlan(tuple(ready), tuple(decisions), tuple(blocked))


def _check_page_budget(blocks, pages):
    current = sum(len(block.asset_hashes) for key, block in blocks.items()
                  if key in sources.PAGE_DESTINATIONS)
    if current + len(pages) > sources.MAX_EMBED_PAGES:
        available = max(0, sources.MAX_EMBED_PAGES - current)
        first = pages[available] if available < len(pages) else pages[-1]
        over_limit = str(first) if first == pages[-1] else f"{first}-{pages[-1]}"
        raise ValueError(
            f"This inclusion has {len(pages)} pages; this report has room for {available} more. "
            f"Over-limit pages {over_limit} would not fit within the {sources.MAX_EMBED_PAGES}-page "
            "report budget. No pages were added."
        )


def whole_pdf_pages(content, blocks, *, destination="mbcx_report"):
    """Return a fresh complete selection, or explain why it cannot be added.

    Compatibility view of :func:`batch_pdf_plan`: the complete selection
    exists only when every page is ready on the whole-file confirmation.
    """
    plan = batch_pdf_plan(content, blocks, destination=destination)
    if plan.already_included:
        return ()
    first = (plan.decisions + plan.blocked)
    if first:
        item = min(first, key=lambda entry: entry.number)
        raise ValueError(f"The complete PDF cannot be added: page {item.number}. {item.reason}. Review individual pages to choose a smaller selection.")
    _check_page_budget(blocks, plan.ready)
    return plan.ready


def _first_image_budget_overflow(profile, content, blocks, assets, pages):
    """Identify the first unfittable source page only after a rejected batch.

    Reuse cached print rasters; do not impose a second pass on a successful
    whole-document inclusion. Existing report images count toward the 60 MiB
    budget, including distinct occurrences of identical content.
    """
    from app import monthly_report_library as library
    from app.monthly_report_section_uploads import MAX_PREPARED_IMAGE_BYTES

    assets = {} if assets is None else assets
    used = 0
    for key, block in blocks.items():
        if key not in sources.PAGE_DESTINATIONS:
            continue
        for reference in block.asset_hashes:
            data = assets[reference] if reference in assets else library.read_asset(
                profile.contract, profile.key, reference)
            used += len(data)
    for number in pages:
        used += len(sources.page_image(profile, content, number).data)
        if used > MAX_PREPARED_IMAGE_BYTES:
            return number
    return None


def prepare_whole_pdf(profile, content, blocks, assets=None, *, destination="mbcx_report",
                      reviewed_decisions=(), period=None):
    """Called only after explicit batch confirmation; failure is atomic.

    ``reviewed_decisions`` names decision pages the operator visually
    reviewed in the batch view; only those may join the ready pages.
    Blocked pages stay out with an explicit exclusion receipt, so the
    partial inclusion is a recorded decision, never silent truncation.
    """
    plan = batch_pdf_plan(content, blocks, destination=destination, profile=profile, period=period)
    if plan.already_included:
        return content, {}
    reviewed = tuple(reviewed_decisions)
    if len(set(reviewed)) != len(reviewed) or not set(reviewed) <= set(plan.decision_numbers):
        raise ValueError("The reviewed page selection changed. Review the pages shown and try again.")
    pending = tuple(item for item in plan.decisions if item.number not in reviewed)
    if pending:
        item = pending[0]
        raise ValueError(f"The complete PDF cannot be added: page {item.number}. {item.reason}. Review individual pages to choose a smaller selection.")
    pages = tuple(sorted((*plan.ready, *reviewed)))
    if not pages:
        item = plan.blocked[0]
        raise ValueError(f"No pages can be added from this PDF: page {item.number}. {item.reason}.")
    _check_page_budget(blocks, pages)
    source = replace(content.source, selected_pages=pages, captions=_captions(content.source))
    # Receipts fingerprint the captioned source, exactly as the page gates
    # recompute them; overrides carry the deliberate-include kinds (#1245).
    overrides = tuple(
        (item.number, page_fingerprint(source, item.number))
        for item in plan.decisions
        if item.number in reviewed and item.kind in OVERRIDABLE_PAGE_KINDS)
    source = replace(
        source,
        client_page_reviews=tuple(
            (number, page_fingerprint(source, number)) for number in pages),
        client_page_include_overrides=tuple(sorted(overrides)),
        client_page_exclusions=tuple(sorted(
            (item.number, page_fingerprint(source, item.number))
            for item in plan.blocked)),
    )
    revised = replace(content, source=source)
    try:
        additions = prepare_section_pages(profile, (revised,), destination, blocks, assets,
                                         only_pages=frozenset((source.id, n) for n in pages), period=period)
    except ValueError as exc:
        if "Prepared images exceed 60 MB" not in str(exc):
            raise
        # The general page renderer fails atomically on size, but its message
        # has no offending page. Diagnose the already-failed batch without
        # reprocessing any successfully committed report content.
        try:
            first = _first_image_budget_overflow(profile, revised, blocks, assets, pages)
        except (ValueError, OSError):
            raise exc
        if first is not None:
            over_limit = str(first) if first == pages[-1] else f"{first}-{pages[-1]}"
            raise ValueError(
                f"Prepared images exceed 60 MB. Over-limit pages {over_limit} "
                "cannot fit this report's image budget. No pages were added."
            ) from exc
        raise
    if len(additions[destination].asset_hashes) != len(pages):
        raise ValueError("The complete PDF could not be prepared. No report pages were changed.")
    return revised, additions


def render_whole_pdf(profile, content, blocks, assets, prefix, editor_prefix, field, *, period, destination="mbcx_report"):
    """None selects the existing individual-page workflow; otherwise one batch."""
    import streamlit as st
    from app.monthly_report_guided import _rich_text_scope
    from app.monthly_report_upload_ui import render_source_details

    label = _destination_label(destination)
    source = content.source
    key = prefix + "_" + source.id + "_whole_pdf"
    if st.toggle("Review individual pages", key=key + "_individual",
                 help="Use saved page choices, captions or a selection smaller than the full PDF."):
        return None
    source = render_source_details(source, profile, prefix + "_" + source.id, field)
    content = replace(content, source=source)
    if destination == "utility_analysis":
        from app.monthly_report_scorecard_pdf_preview import render_scorecard_pdf_preview
        render_scorecard_pdf_preview(profile, content, period=period, key=key)
    problem, plan = "", None
    try:
        plan = batch_pdf_plan(content, blocks, destination=destination, profile=profile, period=period)
        original = sources.source_bytes(profile, source)
    except (ValueError, OSError) as exc:
        problem = str(exc)
    else:
        st.download_button("Download PDF to review", original, file_name=source.filename,
                           mime="application/pdf", key=key + "_download", on_click="ignore")
    reviewed = ()
    include_count = 0
    if problem:
        st.warning(problem)
    elif plan.already_included:
        st.caption(f"All {len(source.page_texts)} PDF pages are already in {label}. Existing page reviews still apply.")
    else:
        total = len(source.page_texts)
        if plan.decisions:
            # Decision pages join only after the operator sees them: show
            # every such page and take one attestation for the shown set,
            # mirroring the financial batch's visual-review contract.
            from app.monthly_report_source_preview import source_thumbnail_uri
            st.caption(f"{len(plan.ready)} pages are ready to include. "
                       f"{len(plan.decisions)} pages need your visual check before they can join:")
            columns = st.columns(3)
            shown = []
            for index, item in enumerate(plan.decisions):
                with columns[index % 3]:
                    try:
                        image = sources.page_image(profile, content, item.number, preview=True)
                        st.image(source_thumbnail_uri(image), caption=f"Page {item.number}", width=220)
                        shown.append(item.number)
                    except (ValueError, OSError) as exc:
                        st.warning(f"Page {item.number} could not be shown: {exc}")
                    st.caption(item.reason)
            attested = st.checkbox(
                "I reviewed the pages shown above: they belong in this report and show no pricing",
                key=key + "_decisions_reviewed_" + _batch_source_fingerprint(source),
                disabled=len(shown) != len(plan.decisions))
            if attested:
                reviewed = tuple(shown)
        for reason in dict.fromkeys(item.reason for item in plan.blocked):
            numbers = tuple(item.number for item in plan.blocked if item.reason == reason)
            st.warning(f"{_named_pages(numbers)} {'stays' if len(numbers) == 1 else 'stay'} out: {reason}")
        # What one click adds. The shown pages join together, after one confirmation.
        include_count = len(plan.ready) + len(plan.decisions)
        if plan.decisions and not reviewed:
            st.caption("Review and confirm the pages above before including this batch.")
        elif include_count == total:
            st.caption(f"Include all {total} pages in their original order. This confirms you checked the complete PDF and its captions for relevant content with no pricing. A written update is optional.")
        elif include_count:
            st.caption(f"Include {include_count} of {total} pages in their original order. "
                       "Pages left out stay available in Review individual pages; nothing is added silently.")
        else:
            st.caption("No pages can be included yet. Review the pages above, or use Review individual pages.")
    # A native click belongs to this exact report, source and page inventory.
    # A changed source/draft gets a different widget ID, not an old approval.
    stamp = hashlib.sha256(repr((_rich_text_scope(editor_prefix), profile, period, destination,
        _batch_source_fingerprint(source), tuple(sorted((k, b.fingerprint) for k, b in blocks.items())),
        reviewed)).encode()).hexdigest()[:24]
    total = len(source.page_texts)
    button_label = (f"Include all {total} PDF pages"
                    if problem or include_count == total or (plan is not None and plan.already_included)
                    else f"Include {include_count} of {total} PDF pages")
    if st.button(button_label, key=key + "_include_" + stamp,
                 disabled=bool(problem) or not include_count or bool(plan and plan.decisions and not reviewed),
                 type="primary"):
        try:
            with st.spinner("Including the PDF pages…"):
                content, additions = prepare_whole_pdf(
                    profile, content, blocks, assets, destination=destination,
                    reviewed_decisions=reviewed, period=period)
        except (ValueError, OSError) as exc:
            st.error(str(exc))
            st.caption("Your report is unchanged. The PDF remains available to retry or review page by page.")
        else:
            from app.monthly_report_upload_ui import _acknowledge_managed_page_edit
            _acknowledge_managed_page_edit(source, content.source, editor_prefix)
            st.session_state[prefix + "_" + source.id + "_source_details_baseline"] = content.source.fingerprint
            st.session_state[editor_prefix + "_period_editor_refresh"] = True
            return content, additions
    return content, {}
