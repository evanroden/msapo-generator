"""Read-only summaries of actual included/accepted text and table tasks.

An uploaded file alone is not reviewed. Scope receipts are used only for the
accepted contribution they cover; original image-page decisions stay separate.
"""
import re
from dataclasses import dataclass

from app.monthly_report_source_scope import (
    USE_PREFIX, _decode, _source_id, accepted_use, source_uses,
)

# These exact route disclosures describe normal extraction, not a failed or
# pending task. Keep them on the original source and in its details. Unknown,
# malformed-content, missing-artwork and unsafe-object notices remain visible
# correction work; never classify them by a broad substring.
_INFORMATIONAL_NOTICES = frozenset({
    "Workbook values use stored formula results; formulas are never executed. Missing cached results remain blank.",
    "DOCX selections are extracted items, not Word page numbers.",
    # MPO frames are extracted as separate pages and each is confirmed in the
    # picture review; this instruction duplicates that decision and never gates.
    "MPO pictures are separate source pages in their original order; review each picture before inclusion.",
    "A color primary picture was identified; its auxiliary frame remains available for review.",
})

# Item-level reading notices whose content is fully retained in the extracted
# source record: provenance and retained artwork, not lost content. Picture
# review, native-art review and the native build guards (native layout and
# visual preservation refuse unresolved divergent artwork outright) own any
# real decision, so these never gate review Continue. Notices about content
# that was NOT extracted (missing or unsupported images, embedded objects or
# macros, unmapped SmartArt, unreadable items, uncached formula results) still
# gate. Match by prefix: the cover-occurrence suffix carries location detail.
_RETAINED_ITEM_NOTES = (
    "Native divider artwork",
    "Unplaced package asset; confirm whether it belongs in this report.",
    "Unlabelled VML artwork: source shape is retained for layout review, not treated as empty text.",
    "Native Word drawing: preserve and review its complete page layout, or add a replacement picture. Nothing is executed during inspection.",
    "Alternate Word representations contain different or unsupported content.",
)

_ITEM_NOTICE = re.compile(r"^Item [1-9][0-9]*: (?P<note>.*)$", re.DOTALL)
_PAGE_NOTICE = re.compile(r"Page (?P<page>[1-9][0-9]{0,2}): (?P<note>.+)", re.DOTALL)
_EXTERNAL_RELS_NOTICE = re.compile(
    r"^(?P<part>[\w./-]+): [1-9][0-9]* external or unsafe relationships were not fetched\.$")

# Chart-inspection failures appended to a retained drawing note by the reader
# (monthly_report_docx_chart_coverage): the chart was not fully read, so its
# content was not extracted and the retained prefix must not clear it.
_CHART_INSPECTION_FAILURES = (
    "has no safe local chart part",
    "exceeds the 512 KiB chart-label inspection budget",
    "could not be read safely",
    "more labels than the 64-item/4096-character review budget",
)


def _retained_item_notice(notice):
    match = _ITEM_NOTICE.match(notice)
    if match is None or not match.group("note").startswith(_RETAINED_ITEM_NOTES):
        return False
    return not any(marker in match.group("note") for marker in _CHART_INSPECTION_FAILURES)


def _external_content_unfetched(notice, unfetched_content_parts):
    """Whether an unfetched-relationships notice may hide missing content.

    External hyperlinks carry no package content. Without re-inspection
    evidence the notice stays blocking.
    """
    match = _EXTERNAL_RELS_NOTICE.match(notice)
    if match is None:
        return False
    if unfetched_content_parts is None:
        return True
    return match.group("part") in unfetched_content_parts


def noted_page(notice, page_count):
    """The page a reader's own note asks a person to look at, or None.

    The PDF reader keeps what it could read and says which page needs a look:
    a photo, a scan, columns, a passage it did not take over. These notes are a
    closed family compared word for word. One this version does not know, or
    one with anything added to it, names no page here and keeps asking.
    """
    from app.monthly_report_pdf_reader import is_page_note
    from app.monthly_report_vendor_passages import passage_notice_page
    from app.ocr import PAGE_REVIEW_NOTICES

    page = passage_notice_page(notice, page_count)
    match = _PAGE_NOTICE.fullmatch(notice)
    if page is not None or match is None:
        return page
    page, note = int(match["page"]), match["note"]
    known = is_page_note(note) or note in {text + "." for text in PAGE_REVIEW_NOTICES}
    return page if known and page <= page_count else None


def page_decided(source, page, *, profile=None):
    """Whether a person has put this exact page in the report or left it out.

    Reuse only the user's existing full-original-page decision. Merely
    changing classification, typing a fact or deselecting is not consent.
    """
    from app.monthly_report_content_policy import page_allowed, page_fingerprint
    if page in source.selected_pages:
        return page_allowed(source, page, profile=profile)
    return dict(source.client_page_exclusions).get(page) == page_fingerprint(source, page)


def unresolved_reading_notices(source, *, unfetched_content_parts=None):
    def gates(notice):
        if notice in _INFORMATIONAL_NOTICES or _retained_item_notice(notice):
            return False
        from app.monthly_report_page_ai_read import is_reader_note
        if is_reader_note(notice):
            return False  # the AI reader's outcome needs nothing from a person (#1780)
        if _EXTERNAL_RELS_NOTICE.match(notice):
            return _external_content_unfetched(notice, unfetched_content_parts)
        page = noted_page(notice, len(source.page_texts))
        return page is None or not page_decided(source, page)

    return tuple(notice for notice in source.notices if gates(notice))


def gating_reading_notices(profile, source):
    """Stored notices that still gate review, re-inspecting external links.

    Stored records are immutable, so a hyperlink-only notice recorded by an
    older reader clears only by re-reading the original's relationship parts.
    The original is resolved across every durable location (library, import
    retention, pool); when it cannot be read the notices stay blocking.
    """
    parts = None
    if source.suffix == ".docx" and any(_EXTERNAL_RELS_NOTICE.match(notice) for notice in source.notices):
        try:
            from lxml import etree
            from app import monthly_report_sources as sources
            from app.monthly_report_import import unfetched_external_content_parts
            parts = unfetched_external_content_parts(
                sources._existing_original_path(profile, source.sha256, source.suffix))
        except (ValueError, OSError, etree.XMLSyntaxError):
            # A malformed relationship part cannot prove the links harmless;
            # the notices stay blocking instead of crashing source rendering.
            parts = None
    return unresolved_reading_notices(source, unfetched_content_parts=parts)


def quiet_notes_caption(source, gating):
    """One line about the reading notes that are not (or no longer) asking for anything."""
    quiet = [notice for notice in source.notices if notice not in gating]
    settled = sum(noted_page(notice, len(source.page_texts)) is not None for notice in quiet)
    ordinary = len(quiet) - settled
    return " ".join(filter(None, (
        f"{ordinary} stored reading note(s) describe normal extraction; they never block review." if ordinary else "",
        f"Your page decisions settled {settled} reading note{'' if settled == 1 else 's'}." if settled else "")))


@dataclass(frozen=True)
class SourceContentReadiness:
    included: bool = False
    accepted: bool = False
    summary: str = "Not included"
    problem: str = ""
    destinations: tuple[str, ...] = ()
    period_bound: bool = False


def content_readiness(draft, source):
    uses = tuple(use for use in source_uses(draft, source.id)
                 if use[0] in {"text", "rows", "follow_up", "organization"})
    if not uses:
        return SourceContentReadiness()
    destinations = tuple(dict.fromkeys(use[1] for use in uses))
    titles = dict((spec.key, section.title) for section in draft.sections for spec in section.blocks)
    locations = ", ".join(dict.fromkeys(titles.get(key, key.replace("_", " ")) for key in destinations))
    blocks = {block.key: block for block in draft.blocks}

    def current_review(use):
        block = blocks.get(use[1])
        if use[0] != "text" or block is None or not block.ai_written or not block.reviewed:
            return False
        from app.monthly_report_ai import ai_references, evidence_fingerprint
        references = ai_references(block)
        return bool(any(_source_id(ref) == source.id for ref in references)
                    and block.ai_evidence_fingerprint and block.ai_evidence_fingerprint ==
                    evidence_fingerprint(draft.sources, references))

    covered = tuple(accepted_use(draft, source, use) for use in uses)
    reviewed = tuple(current_review(use) for use in uses)
    accepted = all(a or b for a, b in zip(covered, reviewed))
    # Wording review is not a reporting-date decision. Only current report
    # contribution receipts bind all of this source's included content to it.
    period_bound = all(covered)
    kinds = {use[0] for use in uses}
    text_label = "Totals accepted" if source.suffix in (".csv", ".xlsx") else "Passage accepted"
    label = (text_label if period_bound and kinds == {"text"} else
             "Tables accepted" if period_bound and kinds == {"rows"} else
             "Content reviewed" if accepted else "Included content")
    problem = ""
    if not accepted:
        # A changed receipt must not become a generic ready label merely
        # because some text still cites the file. Keep this source's precise
        # acceptance task actionable; unrelated sources remain unchanged.
        own_receipt = any(_source_id(_decode(ref[len(USE_PREFIX):]).get("reference")) == source.id
            for use in uses for ref in use[3] if ref.startswith(USE_PREFIX))
        if own_receipt:
            problem = "Review the changed totals or mapped rows."
        elif any(blocks.get(use[1]) is not None and blocks[use[1]].ai_written
                 and not current_review(use) for use in uses):
            problem = "Review the current suggested wording and its evidence."
    return SourceContentReadiness(True, accepted, label + " · " + locations,
                                  problem, destinations, period_bound)
