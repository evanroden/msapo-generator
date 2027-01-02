"""Section-local evidence routing without copying or reclassifying saved sources."""

from dataclasses import dataclass, replace
import re

from app import monthly_report_sources as sources
from app.monthly_report_page_reference import page_identity


SECTION_UPLOADS = {
    "vendor_reports": ("Supporting service reports", "Service report files"),
    "improvements": ("Activity service reports and photos", "Activity service report files"),
    "water_reports": ("Water-treatment reports", "Water-treatment files"),
    "mbcx_report": ("System performance reports", "MBCx report files"),
    "utility_analysis": ("Monthly Scorecards", "Scorecard files"),
    "accounts_receivable_pdf": ("Accounts Receivable statement", "Accounts Receivable statement PDF"),
    # A supplied training progress report prints as pages in Training (#1780).
    "training_summary": ("Training progress reports", "Training report files"),
    # Asset tracker screenshot pages print before the Contract Asset List (#1780).
    "end_of_life": ("Asset tracker pages", "Asset tracker files"),
}
CLASSIFICATION_DESTINATIONS = {
    "Vendor service": "improvements", "Water treatment": "water_reports",
    "MBCx": "mbcx_report", "Utility results": "utility_analysis",
    "Improvement / training photo": "improvements",
}

SOURCE_ROUTE_PREFIX = "section-source-route:v1:"


def source_route(reference):
    """Read routing metadata, never an image inclusion or evidence approval."""
    if not reference.startswith(SOURCE_ROUTE_PREFIX):
        return None
    parts = reference[len(SOURCE_ROUTE_PREFIX):].split(":")
    if (len(parts) != 3 or parts[0] not in SECTION_UPLOADS
            or any(re.fullmatch(r"[0-9a-f]{64}", part) is None for part in parts[1:])):
        return None
    return tuple(parts)


def included_pages(blocks):
    """Retain ownership even when a section is temporarily omitted."""
    result = {}
    for key, block in blocks.items():
        if key not in sources.PAGE_DESTINATIONS or not block.asset_hashes:
            continue
        # Narrative evidence may retain a removed page's reference. Only
        # provenance on an actually included image establishes page ownership.
        from app.monthly_report_asset_review import asset_context
        for index in range(len(block.asset_hashes)):
            for reference in asset_context(block, index):
                identity = page_identity(reference)
                if identity:
                    result.setdefault(identity, set()).add(key)
    return result


def source_destinations(contents, bindings, blocks):
    """Actual draft pages take precedence over session routing and suggestions."""
    owners = {}
    for (source_id, _), destinations in included_pages(blocks).items():
        owners.setdefault(source_id, set()).update(destinations)
    for content in contents:
        identity = content.source.id
        if identity not in owners:
            retained = {key for key, block in blocks.items() for reference in block.references
                        if source_route(reference) == (key, identity, content.source.sha256)}
            slot = bindings.get(identity) or CLASSIFICATION_DESTINATIONS.get(content.source.classification)
            owners[identity] = retained or ({slot} if slot else set())
    return owners


def section_contents(contents, destination, bindings, blocks):
    if destination not in SECTION_UPLOADS:
        raise ValueError("Unknown report section for uploaded pages.")
    owners = source_destinations(contents, bindings, blocks)
    return tuple(c for c in contents if destination in owners[c.source.id])


def pending_pages(contents, destination, blocks):
    """Only new page identities can be appended by a section-local upload."""
    owners = included_pages(blocks)
    result = []
    for content in contents:
        for number in content.source.selected_pages:
            if number in sources.image_numbers(content) and (content.source.id, number) not in owners:
                result.append((content.source.id, number))
    return tuple(result)



@dataclass(frozen=True)
class AutomaticWaterUpload:
    """One file's automatic page decision for a section; not a person's look."""

    content: sources.SourceContent
    pages: tuple[int, ...]
    exceptions: tuple[str, ...]


AutomaticSectionUpload = AutomaticWaterUpload
# Sections whose uploads go in page by page on their own (#1780). MBCx,
# scorecards and the Accounts Receivable statement keep their whole-file step.
AUTOMATIC_DESTINATIONS = frozenset({"water_reports", "improvements", "vendor_reports",
                                    "training_summary", "end_of_life"})


def automatic_section_upload(profile, period, content, blocks, destination):
    """Every read page of a new file goes into the section it was added to (#1780).

    Only pages for another site or month, pages that are blank, signature-only
    or contract terms, and pages whose prices cannot all be covered stay out,
    each with its reason. Pages with no readable text wait for the reader.
    The original file is never changed.
    """
    from app.monthly_report_auto_page_routing import route_pages
    from app.monthly_report_source_scope import preserve_descriptive_scope, recorded_sites
    from app.monthly_report_model import ReportPeriod
    from app.monthly_report_source_details import source_month

    source = content.source
    label = SECTION_UPLOADS.get(destination, ("this section",))[0]
    if destination not in SECTION_UPLOADS or not isinstance(period, ReportPeriod):
        return AutomaticWaterUpload(content, (), ("Choose a report section for this file.",))
    if not sources.image_numbers(content):
        return AutomaticWaterUpload(content, (), ())
    if blocks.get(destination) is not None and blocks[destination].source == "Omit":
        return AutomaticWaterUpload(content, (), (f"{label} is left out of this report; its pages were not changed.",))
    from app.monthly_report_source_details import establish_sites
    source = establish_sites(source, profile)
    content = replace(content, source=source)
    if source_month(source) != (period.year, period.month) or not recorded_sites(source, profile):
        return AutomaticWaterUpload(content, (), (
            "Confirm the file's date and site for this report before its pages go in.",))
    from app.monthly_report_content_policy import admit_read_pages
    source = preserve_descriptive_scope(source, admit_read_pages(source), profile)
    content = replace(content, source=source)
    routes = route_pages((content,), profile, period=period, overrides={source.id: destination},
                         owned=included_pages(blocks))
    permitted, exceptions = [], []
    for route in routes:
        if route.action == "ready" and route.destination == destination:
            conflict = _page_label_conflict(source.page_texts[route.page - 1], period, profile)
            if conflict:
                exceptions.append(f"Page {route.page}: {conflict}")
                continue
            if not sources.prices_can_be_covered(profile, content, route.page, destination):
                exceptions.append(sources.PRICES_NOT_COVERED.format(number=route.page, filename=source.filename))
                continue
            permitted.append(route.page)
        elif route.action in {"blocked", "review"}:
            from app.monthly_report_content_policy import source_page_status
            kind, reason = source_page_status(source, route.page)
            exceptions.append(f"Page {route.page}: {reason if kind == 'review' else route.reason}")
    from app.monthly_report_page_ai_read import unread_pages
    reported = {int(item.split(":")[0].split()[1]) for item in exceptions if item.startswith("Page ")}
    exceptions.extend(f"Page {number}: no text could be read on it, so it stays out of the report."
                      for number in unread_pages(content) if number not in reported)
    return AutomaticWaterUpload(content, tuple(permitted), tuple(exceptions))


_PAGE_SITE_LABEL = re.compile(r"(?im)^[ \t]*(?:facility|site|building)[ \t]*[:=][ \t]*([^\r\n]{1,160})")
# When the work was done; a page that names one is judged by it alone.
_PAGE_EVENT_DATE = re.compile(
    r"(?im)^[ \t]*(?:service date|completed date|sample date|training date|"
    r"date completed|completion date|date of service)[ \t]*[:=][ \t]*([^\r\n]{1,120})")
# A plain date or the date a report was issued, used only when no work date is given.
_PAGE_OTHER_DATE = re.compile(r"(?im)^[ \t]*(?:date|report date)[ \t]*[:=][ \t]*([^\r\n]{1,120})")


def _page_label_conflict(text, period, profile):
    """Why one page stays out: its own site or date label names another site or month.

    The file's first page can set its date and site; a later page that says
    otherwise keeps its own word (#1780).
    """
    names = {" ".join(name.casefold().split()) for facility in profile.facilities
             for name in (facility.key, facility.title, *facility.aliases)}
    if any(" ".join(value.casefold().split()) not in names for value in _PAGE_SITE_LABEL.findall(text)):
        return "its site label names a site outside this report, so it stays out."
    from app.monthly_report_sources import _date
    for value in _PAGE_EVENT_DATE.findall(text) or _PAGE_OTHER_DATE.findall(text):
        when = _date(value)
        if when and when[:7] != period.key:
            return "its date is outside this report's month, so it stays out."
    return None


def automatic_water_upload(profile, period, content, blocks):
    """The Water section's case of automatic_section_upload."""
    if content.source.classification != "Water treatment":
        return AutomaticWaterUpload(content, (), (
            "The file type is not confirmed as Water treatment; use page review to select its destination.",))
    return automatic_section_upload(profile, period, content, blocks, "water_reports")


from app.monthly_report_size_limits import MAX_PREPARED_IMAGES_BYTES
MAX_PREPARED_IMAGE_BYTES = MAX_PREPARED_IMAGES_BYTES


@dataclass(frozen=True)
class WholePdfPreflight:
    """Read-only capacity for including every *remaining* page of one PDF."""

    new_pages: int
    already_included: int
    available_pages: int
    remaining_bytes: int | None = None
    new_image_bytes: int | None = None
    measured_all: bool = False

    @property
    def pages_fit(self):
        return self.new_pages <= self.available_pages

    @property
    def images_fit(self):
        if self.new_image_bytes is None:
            return None
        return (self.measured_all and self.new_image_bytes <= self.remaining_bytes)


def preflight_whole_pdf(profile, content, destination, blocks, assets=None, *,
                        measure_bytes=False):
    """Check a complete PDF before page-by-page approval.

    Does not approve images, change source selection, or insert report assets.
    Counting always checks all PDF pages rather than just auto-suggested pages.
    Exact prepared-image size is optional because print rasterization can be
    expensive; stop counting as soon as an over-budget outcome is proven.
    """
    if destination not in SECTION_UPLOADS or content.source.suffix != ".pdf":
        raise ValueError("Select a PDF and its report section to check whole-document capacity.")
    owners = included_pages(blocks)
    source_id = content.source.id
    images = sources.image_numbers(content)
    incoming = tuple(n for n in images if (source_id, n) not in owners)
    # A source split across sections by an explicit page move still has a
    # meaningful remaining capacity in a section it already has pages in;
    # a PDF whose pages live only in other sections points the operator at
    # its owning section instead.
    slots = {slot for (identity, _), owned in owners.items()
             if identity == source_id for slot in owned}
    if slots and destination not in slots:
        raise ValueError("This PDF already has pages in another section. Review it there; no pages were added.")
    existing = sum(len(block.asset_hashes) for key, block in blocks.items()
                   if key in sources.PAGE_DESTINATIONS)
    capacity = WholePdfPreflight(
        new_pages=len(incoming),
        already_included=len(images) - len(incoming),
        available_pages=max(0, sources.MAX_EMBED_PAGES - existing),
    )
    if not measure_bytes or not capacity.pages_fit:
        return capacity
    from app import monthly_report_library as library
    assets = {} if assets is None else assets
    used = sum(len(assets[ref] if ref in assets else library.read_asset(
        profile.contract, profile.key, ref))
        for key, block in blocks.items() if key in sources.PAGE_DESTINATIONS
        for ref in block.asset_hashes)
    remaining = max(0, MAX_PREPARED_IMAGE_BYTES - used)
    total, measured = 0, 0
    for page in incoming:
        total += len(sources.page_image(profile, content, page).data)
        measured += 1
        if total > remaining:
            break
    return replace(capacity, remaining_bytes=remaining, new_image_bytes=total,
                   measured_all=measured == len(incoming))


def _report_page_refs(blocks):
    return tuple(ref for key, block in (blocks or {}).items()
                 if key in sources.PAGE_DESTINATIONS for ref in block.asset_hashes)


def report_page_count(blocks):
    """Page images the report already holds, checked before any bytes are read."""
    return len(_report_page_refs(blocks))


def report_page_bytes(profile, blocks, assets=None):
    """Prepared image bytes the report already holds (#1418).

    Every path that appends page images checks against what remains, not a
    fresh full allowance, so two additions cannot together pass the limit.
    """
    from app import monthly_report_library as library
    assets = {} if assets is None else assets
    return sum(len(assets[ref] if ref in assets else library.read_asset(
        profile.contract, profile.key, ref)) for ref in _report_page_refs(blocks))


def prepare_section_pages(profile, contents, destination, blocks, assets=None, *,
                          only_pages=None, blank_references=None, period=None):
    """Validate selected source/page additions; never mutate the draft.

    The optional subset permits only pages selected in the *current* explicit
    review interaction, even if other formerly selected pages have since been
    removed from this report. Their original source record stays unchanged.
    """
    if destination not in SECTION_UPLOADS:
        raise ValueError("Unknown report section for uploaded pages.")
    owners = included_pages(blocks)
    pending = set(pending_pages(contents, destination, blocks))
    if only_pages is not None:
        requested = set(only_pages)
        # Ownership is per page: a page another section already owns can
        # never be prepared here (an explicit Move relocates it), while
        # unowned pages of a source split across sections stay preparable.
        by_id = {c.source.id: c for c in contents}
        for identity, number in sorted(requested):
            if owners.get((identity, number), set()) - {destination}:
                filename = by_id[identity].source.filename if identity in by_id else "This file"
                raise ValueError(f"{filename} page {number} is already included in another section. Use Move page there to relocate it; no duplicate pages were added.")
        if not requested or not requested.issubset(pending):
            raise ValueError(
                "The reviewed page selection changed. Reopen that page and choose Include again.")
        pending = requested
    # A source extends a section it already has pages in (split across
    # sections by an explicit move) or starts fresh in a section. A source
    # whose pages live only in other sections refuses here instead of
    # silently splitting further: its existing section owns its updates.
    for content in contents:
        slots = {slot for (identity, _), owned in owners.items()
                 if identity == content.source.id for slot in owned}
        if slots and destination not in slots:
            raise ValueError(f"{content.source.filename} already has pages in another section. Use its existing section to update it; no duplicate pages were added.")
    if not pending:
        return {}
    if destination == "improvements":
        from app.monthly_report_source_details import date_in_period
        from app.monthly_report_source_scope import visual_source_scope_valid
        from app.ocr import SUPPORTED_IMAGE_SUFFIXES
        pending_sources = {identity for identity, _ in pending}
        for content in contents:
            source = content.source
            if source.id not in pending_sources or source.suffix not in SUPPORTED_IMAGE_SUFFIXES:
                continue
            # A visual receipt says what the original looks like, not when
            # or where the work happened. Editable classification does not
            # change a raster original. A native camera file has no text
            # for the per-page date/site checks farther down to inspect.
            if not visual_source_scope_valid(source, profile):
                raise ValueError(f"In source details, confirm the photo site for {source.filename} before adding it.")
            in_period = date_in_period(source, period) if period is not None else None
            if in_period is False:
                raise ValueError(f"{source.filename} is outside this report month. Leave it out or use the correct report.")
            if in_period is not True:
                raise ValueError(f"In source details, confirm the photo date for {source.filename} before adding it.")
    if report_page_count(blocks) + len(pending) > sources.MAX_EMBED_PAGES:
        raise ValueError("Embedding limit is 150 selected image/PDF pages per report. Remove pages before adding more.")
    used_bytes = report_page_bytes(profile, blocks, assets)
    destinations = tuple((c.source.id, destination) for c in contents
                         if any(identity == c.source.id for identity, _ in pending))
    # A default Add is append-only, just like an explicit page selection.
    # Do not re-rasterize or recheck pages already included in this report.
    prepared = sources.prepare_pages(
        profile, contents, destinations, only_pages=frozenset(pending),
        remaining_image_bytes=max(0, MAX_PREPARED_IMAGES_BYTES - used_bytes),
        blank_references=blank_references, period=period)
    result = {}
    for block in prepared:
        indexes = tuple(n for n, reference in enumerate(block.references) if page_identity(reference) in pending)
        if not indexes:
            continue
        updates = dict(asset_hashes=tuple(block.asset_hashes[n] for n in indexes),
                       asset_captions=tuple(block.asset_captions[n] for n in indexes),
                       references=tuple(block.references[n] for n in indexes),
                       client_reviewed_fingerprint="")
        kept, references = set(updates["asset_hashes"]), set(updates["references"])
        updates["asset_provenance"] = tuple((asset, tuple(r for r in refs if r in references))
                                            for asset, refs in block.asset_provenance if asset in kept)
        filtered = replace(block, **updates)
        from app.monthly_report_asset_instances import reindex_asset_instances, with_asset_instances
        filtered = with_asset_instances(filtered, reindex_asset_instances(block, indexes))
        # Every returned page has passed the existing page-level review policy.
        from app.monthly_report_asset_review import approve_all_assets, refresh_asset_source_context
        filtered = refresh_asset_source_context(filtered, tuple(c.source for c in contents))
        filtered = approve_all_assets(filtered)
        result[block.key] = filtered
    return result
