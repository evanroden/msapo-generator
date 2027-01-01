"""One source/page identity for report-only page edits; no storage writes."""
from dataclasses import replace
import re

from app.monthly_report_asset_review import (
    approve_asset, asset_context, pending_asset_indexes, preserve_asset_reviews, refresh_asset_source_context,
)
from app.monthly_report_content_policy import page_allowed, page_fingerprint
from app.monthly_report_saved_pictures_ui import remove_saved_picture
from app.monthly_report_section_uploads import page_identity


def page_asset_index(block, source_id, number):
    """Only an unambiguous one-page/one-image map authorizes an inline edit."""
    if block is None:
        return None
    pair = (source_id, number)
    matches = [n for n in range(len(block.asset_hashes))
               if {identity for ref in asset_context(block, n)
                   if (identity := page_identity(ref)) is not None} == {pair}]
    return matches[0] if len(matches) == 1 else None


def source_managed_pages(block, contents):
    """Unknown/imported artwork keeps its existing explicit recovery editor."""
    if not block.asset_hashes:
        return False
    known = {content.source.id: content for content in contents}
    for n in range(len(block.asset_hashes)):
        pairs = {pair for ref in asset_context(block, n)
                 if (pair := page_identity(ref)) is not None}
        if len(pairs) != 1:
            return False
        source_id, number = next(iter(pairs))
        content = known.get(source_id)
        if content is None or not 1 <= number <= len(content.source.page_texts):
            return False
        if page_asset_index(block, source_id, number) != n:
            return False
    return True


def included_page_caption(block, source, number):
    """An absent source caption inherits the report value; explicit blank does not."""
    captions = dict(source.captions)
    if number in captions:
        return captions[number]
    index = page_asset_index(block, source.id, number)
    return (block.asset_captions[index] if index is not None
            and index < len(block.asset_captions) else "")


def retained_page_section_omission(block):
    """A reviewed new page must not revive a deliberately omitted section.

    An empty optional page slot can receive a newly reviewed PDF. Existing
    writer text, schema, pictures, or captions require the section's own
    explicit re-inclusion action instead of an automatic page merge.
    """
    return (block is not None
            and block.key in {"water_reports", "mbcx_report", "utility_analysis"}
            and block.source == "Omit"
            and bool(block.asset_hashes or block.text.strip() or block.rows or block.extra_tables
                     or block.ai_paragraphs or block.org_nodes or any(c.strip() for c in block.asset_captions)))


def retained_water_omission(block):
    """Compatibility for the existing Water-only re-inclusion editor."""
    return block is not None and block.key == "water_reports" and retained_page_section_omission(block)


def omitted_section_request(block, contents, *, scope=""):
    """Bind a whole-section inclusion choice to its retained pages and sources."""
    references = (*block.references, *(ref for index in range(len(block.asset_hashes))
                                      for ref in asset_context(block, index)))
    identities = {pair[0] for ref in references
                  if (pair := page_identity(ref)) is not None}
    return {"scope": scope, "block_key": block.key, "block_fingerprint": block.fingerprint,
            "sources": tuple(sorted((content.source.id, content.source.fingerprint)
                                    for content in contents if content.source.id in identities))}


def omitted_section_ready(block, contents, profile=None):
    """Reviewing one retained page never approves its omitted companions."""
    if block is None or block.source != "Omit":
        return False
    if not block.asset_hashes:
        return retained_water_omission(block)
    if not source_managed_pages(block, contents):
        return False
    sources = {content.source.id: content.source for content in contents}
    for index in range(len(block.asset_hashes)):
        for reference in asset_context(block, index):
            pair = page_identity(reference)
            if pair is not None:
                identity, number = pair
                source = sources.get(identity)
                if (source is None or number not in source.selected_pages
                        or not 1 <= number <= len(source.page_texts)
                        or not page_allowed(source, number, profile=profile, destination=block.key)):
                    return False
    return not pending_asset_indexes(block, tuple(sources.values()))


def apply_omitted_section_request(contents, blocks, request, *, scope="", profile=None):
    """Include all retained section content only after a distinct scoped choice."""
    key = request.get("block_key") if isinstance(request, dict) else None
    block = blocks.get(key) if isinstance(key, str) else None
    if (block is None or block.source != "Omit"
            or request != omitted_section_request(block, contents, scope=scope)):
        raise ValueError("This section changed after the inclusion action was opened. Your report is unchanged; review the retained pages again.")
    if not omitted_section_ready(block, contents, profile=profile):
        raise ValueError("Review every retained page before including this section. It remains left out of this report.")
    included = replace(block, source="This month", reviewed_fingerprint="", client_reviewed_fingerprint="")
    return {block.key: preserve_asset_reviews(block, included)}


def leave_pages_out(source, numbers):
    """Record that these original pages stay out of the report; the saved file itself is unchanged."""
    def without(pairs):
        return {number: receipt for number, receipt in pairs if number not in numbers}
    return replace(source, selected_pages=tuple(n for n in source.selected_pages if n not in numbers),
                   client_page_reviews=tuple(sorted(without(source.client_page_reviews).items())),
                   client_page_include_overrides=tuple(sorted(without(source.client_page_include_overrides).items())),
                   client_page_exclusions=tuple(sorted({**without(source.client_page_exclusions), **{
                       number: page_fingerprint(source, number) for number in numbers}}.items())))


def take_pages_back(source, numbers, ticked=()):
    """These pages were left out and are undecided again. The ticked ones are offered for the report again."""
    return replace(source, selected_pages=tuple(sorted({*source.selected_pages, *ticked})),
                   client_page_exclusions=tuple((number, receipt) for number, receipt in source.client_page_exclusions
                                                if number not in numbers))


def _arranged(block, order, **changes):
    """The same pages in another order; every review stays with its own page."""
    from app.monthly_report_asset_instances import reindex_asset_instances, with_asset_instances
    updated = replace(block, asset_hashes=tuple(block.asset_hashes[n] for n in order),
                      asset_captions=tuple(block.asset_captions[n] if n < len(block.asset_captions) else "" for n in order),
                      reviewed_fingerprint="", client_reviewed_fingerprint="", **changes)
    return preserve_asset_reviews(block, with_asset_instances(updated, reindex_asset_instances(block, order)))


def _is_certificate(source):
    """A file that is a certificate itself: its name says so, or a title on its first page."""
    opening = [line for line in (source.page_texts or ("",))[0].splitlines() if line.strip()][:6]
    return bool(re.search(r"(?i)(?<![a-z])(?:certificates?|certs?|coa)(?![a-z])", source.filename)
                or re.search(r"(?im)\bcertificates? of (?:analysis|calibration|testing|treatment|compliance|conformance|conformity)\b"
                             r"|^[^\d\n:]{0,60}\bcertificate\s*$", "\n".join(opening)))


def certificates_last(before, block, sources):
    """Put Water pages that were just added ahead of a separate certificate, which closes the section.

    Pages the report already had keep their order, and so does an order a person chose.
    """
    from app.monthly_report_asset_instances import asset_instances, has_custom_source_page_order, source_page_identity
    if block.key != "water_reports" or block.manual_page_order or has_custom_source_page_order(block):
        return block
    certificates = {source.id for source in sources if _is_certificate(source)}
    items = asset_instances(block)
    had = {item.key for item in asset_instances(before)} if before is not None else set()
    closing = {n for n, item in enumerate(items)
               if (page := source_page_identity(item)) is not None and page[0] in certificates}
    start = len(items)
    while start and (start - 1 in closing or items[start - 1].key not in had):
        start -= 1
    order = (*range(start), *sorted(range(start, len(items)), key=closing.__contains__))
    return block if order == tuple(range(len(items))) else _arranged(block, order)


def revise_included_page(block, source, number, action, *, caption=None, all_sources=(), profile=None):
    """Return an atomic draft/source change without changing the original bytes."""
    index = page_asset_index(block, source.id, number)
    if index is None:
        raise ValueError("This artwork is not mapped to one source page. Use its included-picture editor; no pages were changed.")
    if not 1 <= number <= len(source.page_texts):
        raise ValueError("The source page is unavailable. No pages were changed.")
    # A button click can submit an unblurred caption in the same native event.
    # Apply it within this guarded operation, before review/omit/reorder. The
    # receipt baseline is checked by apply_page_request before either change.
    if caption is not None and action != "caption":
        block, source = revise_included_page(block, source, number, "caption",
                                             caption=caption, all_sources=all_sources,
                                             profile=profile)
    if action == "omit":
        revised = leave_pages_out(source, (number,))
        removed = remove_saved_picture(block, index)
        from app.monthly_report_section_uploads import included_pages, SOURCE_ROUTE_PREFIX, SECTION_UPLOADS
        if block.key in SECTION_UPLOADS:
            if not any(identity == source.id for identity, _ in included_pages({block.key:removed})):
                # The last page supplied the durable route after a reload.
                # Retain only its placement; exclusions and ordinary review
                # still decide whether any page may be added again.
                route = SOURCE_ROUTE_PREFIX + ":".join((block.key, source.id, source.sha256))
                removed = replace(removed, references=tuple(dict.fromkeys((*removed.references, route))))
        return removed, revised
    if action in {"earlier", "later"}:
        other = index + (-1 if action == "earlier" else 1)
        if not 0 <= other < len(block.asset_hashes):
            return block, source
        order = list(range(len(block.asset_hashes)))
        order[index], order[other] = order[other], order[index]
        from app.monthly_report_asset_instances import ordered_source_pages, reindex_asset_instances
        return _arranged(block, order, manual_page_order=(
            ordered_source_pages(reindex_asset_instances(block, order))
            if block.key == "water_reports" else block.manual_page_order)), source
    if action not in {"caption", "review"}:
        raise ValueError("Unknown report-page action. No pages were changed.")
    page_caption = caption if caption is not None else included_page_caption(block, source, number)
    captions = dict(source.captions)
    captions[number] = page_caption
    source = replace(source, captions=tuple(sorted(captions.items())))
    captions = list(block.asset_captions) + [""] * max(0, len(block.asset_hashes) - len(block.asset_captions))
    captions[index] = page_caption
    updated = preserve_asset_reviews(block, replace(block, asset_captions=tuple(captions),
                                                   reviewed_fingerprint="", client_reviewed_fingerprint=""))
    from app.monthly_report_asset_instances import asset_instances, with_asset_instances
    instances = list(asset_instances(updated))
    instances[index] = replace(instances[index], source_caption=page_caption)
    updated = with_asset_instances(updated, instances)
    if action == "review":
        reviews, exclusions = dict(source.client_page_reviews), dict(source.client_page_exclusions)
        reviews[number] = page_fingerprint(source, number)
        exclusions.pop(number, None)
        source = replace(source, selected_pages=tuple(sorted(set((*source.selected_pages, number)))),
                         client_page_reviews=tuple(sorted(reviews.items())),
                         client_page_exclusions=tuple(sorted(exclusions.items())))
        if not page_allowed(source, number, profile=profile, destination=block.key):
            raise ValueError("This page or caption cannot be included. Correct it or leave this page out.")
    context = tuple(source if s.id == source.id else s for s in all_sources)
    if not any(s.id == source.id for s in context):
        context = (*context, source)
    updated = refresh_asset_source_context(updated, context)
    return (approve_asset(updated, index) if action == "review" else updated), source


def _move_included_page(contents, blocks, content, block, number, destination, caption, profile, period):
    """Relocate one included page by explicit action; every gate re-checked.

    The page keeps its caption, review receipts and selection; only its
    section changes. Any refusal raises before a draft change is returned,
    so the caller's draft stays exactly as it was.
    """
    from app import monthly_report_sources as sources
    from app.monthly_report_auto_page_routing import route_pages
    from app.monthly_report_section_uploads import included_pages, SECTION_UPLOADS, SOURCE_ROUTE_PREFIX
    from app.monthly_report_setup import merge_blocks

    source = content.source
    if destination not in sources.PAGE_DESTINATIONS:
        raise ValueError("Choose a report section to move this page to. No pages were changed.")
    if destination == block.key:
        raise ValueError(f"Page {number} is already in this section. No pages were changed.")
    index = page_asset_index(block, source.id, number)
    if index is None:
        raise ValueError("This artwork is not mapped to one source page. Use its included-picture editor; no pages were changed.")
    if included_pages(blocks).get((source.id, number), set()) != {block.key}:
        raise ValueError("This page has conflicting ownership in more than one section. Review its placement before moving it; no pages were changed.")
    moved_hash = block.asset_hashes[index]
    for other_key, other in blocks.items():
        # Provenance alone can miss a duplicated picture whose copy carries
        # the page reference without provenance; the same image bytes backed
        # by this page's reference in another section is also a conflict.
        if (other_key != block.key and other_key in sources.PAGE_DESTINATIONS
                and moved_hash in other.asset_hashes
                and any(page_identity(ref) == (source.id, number) for ref in other.references)):
            raise ValueError("This page has conflicting ownership in more than one section. Review its placement before moving it; no pages were changed.")
    target = blocks.get(destination)
    if target is not None and target.source == "Omit" and (
            retained_page_section_omission(target) or target.asset_hashes or target.text.strip()
            or target.rows or target.extra_tables or target.ai_paragraphs or target.org_nodes
            or any(c.strip() for c in target.asset_captions)):
        raise ValueError("That section is left out of this report with retained content. Include that section first, then move the page; no pages were changed.")
    # The human caption travels with the page. A delivered caption edit syncs
    # first, so the gate oracle below refuses until the new caption is
    # reviewed, exactly like a fresh inclusion. prepare_pages rebuilds the
    # caption from the source, regenerating the auto "filename · page/item
    # N" default when the source has no caption entry, so only that auto
    # default may skip the sync: materializing it would change the page
    # fingerprint and orphan the receipt that covers the blank fingerprint.
    # A hand-written caption held only on the block is materialized into
    # the source instead, and its receipt carried to the new fingerprint:
    # the caption itself is unchanged, only recorded where prepare_pages
    # reads it, so the page stays reviewed (and the gate now sees the real
    # caption).
    included = included_page_caption(block, source, number)
    effective = caption if caption is not None else included
    captions = dict(source.captions)
    delivered_change = caption is not None and caption != included
    auto_caption = f"{source.filename} · page/item {number}"
    if captions.get(number) != effective and (
            delivered_change or number in captions or effective != auto_caption):
        carry = (not delivered_change
                 and dict(source.client_page_reviews).get(number) == page_fingerprint(source, number))
        block, source = revise_included_page(block, source, number, "caption", caption=effective,
                                             all_sources=tuple(c.source for c in contents),
                                             profile=profile)
        if carry:
            reviews = dict(source.client_page_reviews)
            reviews[number] = page_fingerprint(source, number)
            source = replace(source, client_page_reviews=tuple(sorted(reviews.items())))
        index = page_asset_index(block, source.id, number)
        if index is None:
            raise ValueError("This artwork is not mapped to one source page. Use its included-picture editor; no pages were changed.")
    moved_content = replace(content, source=source)
    routes = route_pages((moved_content,), profile, period=period,
                         overrides={source.id: destination}, owned={})
    route = next((r for r in routes if r.page == number), None)
    if route is None or route.action != "ready" or route.destination != destination:
        reason = route.reason if route is not None and route.reason else "Review this page before including it."
        raise ValueError(f"Page {number} cannot move to the chosen section. {reason} No pages were changed.")
    removed_context = {ref for ref in asset_context(block, index) if ref in block.references}
    retained_context = {ref for n in range(len(block.asset_hashes)) if n != index
                        for ref in asset_context(block, n)}
    removed = remove_saved_picture(block, index)
    # The moved page's own reference now belongs to the target block; a
    # reference no remaining picture backs must not linger in the old block
    # unless retained native content is still cited through it. Native
    # contributions are discovered through block.references, so dropping the
    # last citation of a source would silently orphan that content's
    # provenance; a reference another remaining citation covers is dropped.
    discarded = removed_context - retained_context
    if discarded:
        native = bool(block.text.strip() or block.rows or block.extra_tables
                      or block.ai_paragraphs or block.org_nodes)
        if native:
            cited = {identity[0] for ref in removed.references if ref not in discarded
                     if (identity := page_identity(ref)) is not None}
            discarded = {ref for ref in discarded
                         if not ((identity := page_identity(ref)) is not None
                                 and identity[0] not in cited)}
        if discarded:
            removed = replace(removed, references=tuple(ref for ref in removed.references if ref not in discarded))
    if block.key in SECTION_UPLOADS and not any(
            identity == source.id for identity, _ in included_pages({block.key: removed})):
        # The source's last page supplied the durable route after a reload.
        route_ref = SOURCE_ROUTE_PREFIX + ":".join((block.key, source.id, source.sha256))
        removed = replace(removed, references=tuple(dict.fromkeys((*removed.references, route_ref))))
    blank_references = []
    prepared = sources.prepare_pages(profile, (moved_content,), ((source.id, destination, number),),
                                     blank_references=blank_references, period=period)
    if (source.id, number) in blank_references:
        raise ValueError(f"Page {number} prints blank and cannot move to another section. "
                         "Its original and review are retained. No pages were changed. "
                         "Use the page’s remove action to leave it out of the report.")
    incoming = next((b for b in prepared if b.key == destination), None)
    if incoming is None:
        raise ValueError(f"Page {number} could not be prepared for that section. No pages were changed.")
    merged = certificates_last(target, merge_blocks(target, incoming), tuple(c.source for c in contents))
    if target is not None and target.source == "Omit":
        # An empty left-out slot receives the page as retained content; the
        # move never switches a deliberately omitted section back on.
        merged = replace(merged, source="Omit")
    updated = tuple(replace(c, source=source) if c.source.id == source.id else c for c in contents)
    return updated, {block.key: removed, destination: merged}


def apply_page_request(contents, blocks, request, profile=None, assets=None, period=None):
    """A stale callback never acts on a different source or newer draft page."""
    fields = ("source_id", "source_fingerprint", "block_key", "block_fingerprint", "action")
    if (not isinstance(request, dict) or any(not isinstance(request.get(k), str) for k in fields)
            or type(request.get("number")) is not int
            or ("caption" in request and not isinstance(request["caption"], str))
            or request["action"] not in {"omit", "review", "earlier", "later", "caption", "move"}
            or (request.get("action") == "caption" and "caption" not in request)
            or (request.get("action") == "move" and not isinstance(request.get("destination"), str))):
        raise ValueError("This page action could not be recovered. Your report is unchanged; choose the page action again.")
    source_id, key, number = request["source_id"], request["block_key"], request["number"]
    matches = [c for c in contents if c.source.id == source_id]
    content = matches[0] if len(matches) == 1 else None
    block = blocks.get(key)
    if (content is None or block is None
            or block.fingerprint != request["block_fingerprint"]
            or content.source.fingerprint != request["source_fingerprint"]):
        raise ValueError("This page changed after the action was opened. Your current report is unchanged; review the page again.")
    if request.get("caption") == "" and request["action"] != "caption":
        # A blank delivery must not silently erase a caption. The live
        # browser can deliver an empty caption-widget value when the widget
        # remounts, even though the operator's caption is intact in the
        # source and block; reviewing that blank (the served Step 7 loss)
        # erases it everywhere downstream. Move, omit and reorder never
        # clear a caption, so a blank delivered with them is treated as no
        # caption delivery. A review honors a blank delivered from a
        # reviewed state (the operator cleared the box and clicked Include
        # in one submission), but not when a caption edit is already
        # pending in the source: that blank contradicts the edited caption
        # the operator is re-including. A genuine clear in that state first
        # revises inline, leaving the page unreviewed with a blank source
        # caption, so the follow-up review clears normally.
        source = content.source
        pending_edit = (dict(source.client_page_reviews).get(number)
                        != page_fingerprint(source, number))
        if included_page_caption(block, source, number) and (
                request["action"] != "review"
                or (pending_edit and dict(source.captions).get(number))):
            request = {k: v for k, v in request.items() if k != "caption"}
    if request["action"] == "move":
        return _move_included_page(contents, blocks, content, block, number,
                                   request["destination"], request.get("caption"),
                                   profile, period)
    revised, source = revise_included_page(block, content.source, number, request["action"],
                                           caption=request.get("caption"),
                                           all_sources=tuple(c.source for c in contents),
                                           profile=profile)
    return (tuple(replace(c, source=source) if c.source.id == source_id else c for c in contents),
            {key: revised})
