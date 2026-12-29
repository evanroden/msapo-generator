"""Immutable report definitions, shared by the editor, checks and renderer.

Profiles describe scope explicitly: a regional title is not a facility, and a
facility alias must never become a second member of a report. Synthetic builders
are regression fixtures only; the application uses saved real-report profiles.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import re
from dataclasses import asdict, dataclass, replace
from datetime import date
from typing import Literal
from app.monthly_report_financial_policy import SourceFinancialReview, ReviewedFinancialPage


BlockType = Literal[
    "image_page", "image_grid", "pdf_pages", "rich_text", "table",
    "stock_text", "work_order_grid",
]
BLOCK_SOURCES = (
    "Library", "Last month", "This month", "Replace once",
    "Replace and save to library", "Stock text", "Omit",
)
COVER_ASSET_KEYS = ("brand_logo", "client_logo", "cover_photo")


@dataclass(frozen=True)
class Facility:
    key: str
    title: str
    aliases: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.key.strip() or not self.title.strip():
            raise ValueError("Facility identity and title are required")


@dataclass(frozen=True)
class ReportProfile:
    contract: str
    key: str
    title: str
    facilities: tuple[Facility, ...]
    scope_type: Literal["individual", "multi_site", "regional"] = "individual"
    section_order: tuple[str, ...] = ()
    default_block_sources: tuple[tuple[str, str], ...] = ()
    template: str = "monthly_review_v1"
    excluded_sections: tuple[str, ...] = ()
    # Imported tables keep their actual schema instead of dropping extra cells.
    block_overrides: tuple[BlockSpec, ...] = ()
    section_titles: tuple[tuple[str, str], ...] = ()
    section_block_order: tuple[tuple[str, tuple[str, ...]], ...] = ()
    imported_from: str = ""
    asset_tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.scope_type not in ("individual", "multi_site", "regional"):
            raise ValueError("Unknown profile scope")
        if not self.facilities or len({f.key for f in self.facilities}) != len(self.facilities):
            raise ValueError("A profile needs unique facility identities")
        if self.scope_type == "individual" and len(self.facilities) != 1:
            raise ValueError("An individual report covers exactly one facility")
        identities = {}
        for facility in self.facilities:
            for name in (facility.title, *facility.aliases):
                normalized = " ".join(name.casefold().split())
                if normalized in identities and identities[normalized] != facility.key:
                    raise ValueError("A facility alias cannot identify two different facilities")
                if normalized:
                    identities[normalized] = facility.key


@dataclass(frozen=True)
class ReportPeriod:
    year: int
    month: int

    def __post_init__(self) -> None:
        date(self.year, self.month, 1)

    @classmethod
    def previous(cls, today: date) -> ReportPeriod:
        return cls(today.year - 1, 12) if today.month == 1 else cls(today.year, today.month - 1)

    @property
    def start(self) -> date:
        return date(self.year, self.month, 1)

    @property
    def end(self) -> date:
        return date(self.year, self.month, calendar.monthrange(self.year, self.month)[1])

    @property
    def label(self) -> str:
        return f"{calendar.month_name[self.month]} {self.year}"

    @property
    def key(self) -> str:
        return f"{self.year:04d}-{self.month:02d}"


@dataclass(frozen=True)
class ColumnSpec:
    key: str
    title: str
    type: Literal["text", "date", "number", "currency", "boolean"] = "text"


CONTACT_COLUMNS = (
    ColumnSpec("facility", "Facility"), ColumnSpec("role", "Role"),
    ColumnSpec("name", "Name"), ColumnSpec("phone", "Phone"),
    ColumnSpec("email", "Email"),
)


@dataclass(frozen=True)
class BlockSpec:
    key: str
    type: BlockType
    required: bool = False
    allowed_sources: tuple[str, ...] = BLOCK_SOURCES
    stock_text_keys: tuple[str, ...] = ()
    columns: tuple[ColumnSpec, ...] = ()

    def __post_init__(self) -> None:
        # The original image-capable contact block also receives the editor's
        # five-field rows. Give that legacy form its schema on restoration as
        # well as first use. Never derive headings from a person or an old
        # client's source row, and never replace an explicit imported schema.
        # Keep image_page: an approved contact-page image remains supported.
        if self.key == "contact_matrix" and self.type == "image_page" and not self.columns:
            object.__setattr__(self, "columns", CONTACT_COLUMNS)


@dataclass(frozen=True)
class SectionSpec:
    key: str
    number: str
    title: str
    blocks: tuple[BlockSpec, ...]
    divider_asset: str = ""
    included: bool = True
    appendix: bool = False


@dataclass(frozen=True)
class ReportTable:
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    reference: str = ""


def _continuation_fold(extra_tables):
    """Fold headerless continuation fragments into their header table.

    A source table split across pages is imported as one table with the
    column header and one or more continuation tables whose rows repeat the
    shape without repeating the header. A fragment folds into the preceding
    folded table only when every row matches that table's width and it holds
    real content; anything else stays separate. Source identity stays in the
    plan and review record; only the rendered view merges. Returns the
    folded tables and the original indices that were folded away.
    """
    folded = []
    consumed = set()
    for index, table in enumerate(extra_tables):
        if (not table.columns and table.rows and folded
                and all(len(row) == len(folded[-1].columns) for row in table.rows)
                and any(cell is not None and str(cell).strip() for row in table.rows for cell in row)):
            folded[-1] = replace(folded[-1], rows=folded[-1].rows + tuple(table.rows))
            consumed.add(index)
            continue
        folded.append(table)
    return folded, consumed


def fold_continuation_tables(extra_tables):
    """The renderable view of imported tables with continuations merged."""
    return _continuation_fold(extra_tables)[0]


def folded_continuation_indices(extra_tables):
    """Indices of fragments a fold absorbs, so checks do not flag them."""
    return _continuation_fold(extra_tables)[1]


@dataclass(frozen=True)
class BandedWorkOrderTable(ReportTable):
    # The physical master reference alone does not prove a site's identity
    # after a profile change. These are saved with the reviewed table, but are
    # never emitted as hidden Word-cell values.
    band_site_key: str = ""
    band_category: str = ""


@dataclass(frozen=True)
class AnchoredTable(ReportTable):
    # The source paragraph this table followed in its Word section. Only the
    # built-in design uses it to put the table back under that paragraph;
    # plain/legacy tables keep their historical fingerprints and placement.
    anchor: str = ""
    # When pictures came first in the source, the first paragraph written
    # after them; that paragraph, the rest up to this table, and the table
    # follow the pictures again.
    lead: str = ""


@dataclass(frozen=True)
class EmphasizedTable(AnchoredTable):
    # Zero-based data-row position and exact reviewed cells. An edited row
    # does not inherit a source-only emphasis assertion by position alone.
    bold_rows: tuple[tuple[int, tuple[str, ...]], ...] = ()

    def __post_init__(self):
        # Native editing/deleting rows must retire stale evidence before save.
        object.__setattr__(self, 'bold_rows', tuple(
            (index, cells) for index, cells in self.bold_rows
            if type(index) is int and 0 <= index < len(self.rows)
            and tuple(self.rows[index]) == tuple(cells)))


@dataclass(frozen=True)
class TrainingSessionTable(ReportTable):
    # Identity of each accepted row snapshot. Only explicit session mutations
    # add this metadata; plain/legacy tables keep their historical fingerprints.
    # Tokens never become editable/exported columns.
    row_tokens: tuple[str, ...] = ()


@dataclass(frozen=True)
class OrgChartNode:
    key: str
    name: str = ""
    role: str = ""
    reports_to: str = ""
    team: str = ""


@dataclass(frozen=True)
class AssetInstance:
    """One report occurrence of immutable image bytes, with its own provenance."""
    key: str
    asset: str
    references: tuple[str, ...] = ()
    # None means an older/manual image has no established source-caption base.
    # An explicit empty source caption is a real value, not missing metadata.
    source_caption: str | None = None


@dataclass(frozen=True)
class CoverOriginalOccurrence:
    occurrence_id: str
    scope: str
    sha256: str
    byte_count: int
    derivative: str
    policy: str


@dataclass(frozen=True)
class ResolvedBlock:
    key: str
    source: str
    text: str = ""
    rows: tuple[tuple[str, ...], ...] = ()
    asset_hashes: tuple[str, ...] = ()
    references: tuple[str, ...] = ()
    ai_written: bool = False
    reviewed_fingerprint: str = ""
    pending_library_save: bool = False
    asset_captions: tuple[str, ...] = ()
    extra_tables: tuple[ReportTable, ...] = ()
    client_reviewed_fingerprint: str = ""
    ai_evidence_fingerprint: str = ""
    ai_paragraphs: tuple[DraftParagraph, ...] = ()
    org_nodes: tuple[OrgChartNode, ...] = ()
    photos_per_page: int = 1
    # Picture review is independent of surrounding prose and table edits. The
    # provenance map is keyed by content-addressed asset reference, not position.
    client_asset_reviews: tuple[str, ...] = ()
    # An imported workflow can be usable under the contract's standing
    # decision without being a new manual decision on every later report save.
    # Keep its exact asset and source identity through saved drafts.
    automatic_workflow_reviews: tuple[tuple[str, str], ...] = ()
    # Pictures the operator explicitly left for correction, by the same
    # content-bound fingerprint, in deferral order. Durable review metadata
    # like the approvals above: a reload must restore the choice exactly.
    client_asset_deferrals: tuple[str, ...] = ()
    asset_provenance: tuple[tuple[str, tuple[str, ...]], ...] = ()
    asset_instances: tuple[AssetInstance, ...] = ()
    cover_original: CoverOriginalOccurrence | None = None
    # Exact references added by successful Water Use actions, not refs already
    # present for other content. A later Replace may retire only these.
    water_prose_references: tuple[str, ...] = ()
    # An explicit, report-local decision to use this exact contact picture for
    # the built-in organization layout. It does not approve the picture itself.
    contact_layout_receipt: str = ""
    # Source-page positions recorded by an explicit arrangement. Retain these
    # when a page is excluded so a later inclusion can restore its position.
    manual_page_order: tuple[tuple[str, int], ...] = ()

    @property
    def fingerprint(self) -> str:
        # Review is evidence-specific, not a sticky boolean. New sources must
        # invalidate it even if the visible paragraph happens to be unchanged.
        value = asdict(replace(self, reviewed_fingerprint="", client_reviewed_fingerprint=""))
        # Preserve the historical content digest so an exact legacy approval can
        # be migrated safely. Neither review metadata nor its derived provenance
        # map changes the content represented by the original fields.
        value.pop("client_asset_reviews")
        value.pop("automatic_workflow_reviews")
        value.pop("client_asset_deferrals")
        value.pop("asset_provenance")
        value.pop("water_prose_references")
        if not self.manual_page_order:
            value.pop("manual_page_order")
        if self.cover_original is None:
            value.pop("cover_original")
        if not self.contact_layout_receipt:
            value.pop("contact_layout_receipt")
        # A new occurrence is a structural edit even when bytes/caption match a
        # removed image. Bind native callbacks to its incarnation while keeping
        # unchanged pre-occurrence historical fingerprints exactly compatible.
        if self.asset_instances:
            value["asset_instances"] = tuple(item.key for item in self.asset_instances)
        else:
            value.pop("asset_instances")
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    @property
    def reviewed(self) -> bool:
        return not self.ai_written or self.reviewed_fingerprint == self.fingerprint


@dataclass(frozen=True)
class EvidenceFact:
    id: str
    source_id: str
    page: int
    kind: str
    text: str
    quote: str
    date: str = ""
    facility: str = ""
    vendor: str = ""
    tags: tuple[str, ...] = ()
    status: str = ""
    flags: tuple[str, ...] = ()
    # Populated by newly read AI facts; empty values preserve saved human/legacy
    # records without manufacturing evidence from missing original files.
    source_sha256: str = ""
    page_sha256: str = ""


@dataclass(frozen=True)
class DraftParagraph:
    text: str
    fact_ids: tuple[str, ...]
    references: tuple[str, ...]
    flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReportSource:
    id: str
    filename: str
    sha256: str
    suffix: str
    classification: str = "Reference only"
    confidence: str = "low"
    vendor: str = ""
    service_date: str = ""
    facility: str = ""
    tags: tuple[str, ...] = ()
    work_order: str = ""
    actions: str = ""
    findings: str = ""
    recommendations: str = ""
    follow_ups: str = ""
    quotes: str = ""
    out_of_limit: str = ""
    page_texts: tuple[str, ...] = ()
    selected_pages: tuple[int, ...] = ()
    needs_vision: tuple[int, ...] = ()
    captions: tuple[tuple[int, str], ...] = ()
    notices: tuple[str, ...] = ()
    client_page_reviews: tuple[tuple[int, str], ...] = ()
    client_page_exclusions: tuple[tuple[int, str], ...] = ()
    # Deliberate-include receipts for signature/legal/blank pages the
    # operator chose to include despite detection (#1245). Each receipt is
    # bound to the exact page fingerprint; pricing is never overridable.
    client_page_include_overrides: tuple[tuple[int, str], ...] = ()
    facts: tuple[EvidenceFact, ...] = ()
    # Explicit source/site correction, bound to the source revision. Empty
    # preserves all legacy fingerprints; it never implies accepted scope.
    scope_review: str = ""
    # Exact native PDF text-block offsets plus span digest; never inferred wraps.
    pdf_text_blocks: tuple[tuple[int, int, int, str], ...] = ()
    financial_source_review: SourceFinancialReview | None = None
    financial_page_reviews: tuple[ReviewedFinancialPage, ...] = ()
    # Message envelope identity and 1-based direct-attachment position. Neither
    # changes the child original digest nor implies an approved work event.
    attachment_parent_sha256: str = ""
    attachment_index: int = 0

    @property
    def fingerprint(self) -> str:
        return _digest(self)
    # Month-only date ("YYYY-MM") from the document's own title page when it names no day.
    service_month: str = ""


@dataclass(frozen=True)
class ReportFollowUp:
    key: str
    category: str
    text: str
    carried_from: str
    status: str = "ongoing"
    update: str = ""
    evidence_note: str = ""
    references: tuple[str, ...] = ()
    included: bool = True
    reviewed_fingerprint: str = ""
    # The report month whose review last stated a carried issue's update or
    # status. Empty when unknown, or for an item without a carried claim.
    update_period: str = ""
    # Original Word item/row identity for a carried candidate. This is
    # provenance only; current review and source scope remain separate.
    source_item_ref: str = ""


def followup_record(item: ReportFollowUp) -> dict:
    """Follow-up fields; an empty month stamp leaves earlier digests unchanged."""
    record = asdict(item)
    if not record["update_period"]:
        record.pop("update_period")
    if not record["source_item_ref"]:
        record.pop("source_item_ref")
    return record


@dataclass(frozen=True)
class CoverRecoveryRequest:
    occurrence_id: str
    report_identity: str
    scope: str
    sha256: str
    byte_count: int
    baseline: str
    bound_revision: int
    status: str = "pending"
    events: tuple[str, ...] = ()
    derivative: str = ""
    policy: str = ""
    reason: str = ""


@dataclass(frozen=True)
class WaterDraftReview:
    """Private working wording; never exported without an explicit Use action."""
    text: str
    scope: str
    evidence: str
    baseline: str
    approved: str = ""
    dismissed: bool = False
    epoch: int = 0


@dataclass(frozen=True)
class ReportDraft:
    profile: ReportProfile
    period: ReportPeriod
    prepared_by: str
    sections: tuple[SectionSpec, ...]
    blocks: tuple[ResolvedBlock, ...]
    address_line: str = ""
    synthetic: bool = False
    sources: tuple[ReportSource, ...] = ()
    follow_ups: tuple[ReportFollowUp, ...] = ()
    cover_recovery_request: CoverRecoveryRequest | None = None
    # Report-owned, source-bound normalized row review receipts. JSON strings
    # keep the frozen draft immutable and travel with snapshots/recovery.
    source_row_reviews: tuple[str, ...] = ()
    # Explicit report-local exclusions; never a source/site/export approval.
    source_coverage_receipts: tuple[str, ...] = ()
    # Report-only section choices preserve content and never edit the design.
    omitted_sections: tuple[str, ...] = ()
    water_draft_review: WaterDraftReview | None = None

    @property
    def fingerprint(self) -> str:
        return _digest(self)


@dataclass(frozen=True)
class ReportSnapshot:
    profile: ReportProfile
    month: ReportPeriod
    resolved_blocks: tuple[ResolvedBlock, ...]
    open_issues: tuple[str, ...]
    pending_proposals: tuple[str, ...]
    generated_at: str


def _digest(value: object) -> str:
    record = asdict(value)
    # Empty optional fact anchors must not rewrite historical fingerprints,
    # including the digest of an unchanged report and its review receipts.
    def retain_legacy_fact_identity(source_record):
        for fact in source_record.get("facts", ()):
            if not fact.get("source_sha256"):
                fact.pop("source_sha256", None)
            if not fact.get("page_sha256"):
                fact.pop("page_sha256", None)

    if isinstance(value, ReportSource):
        retain_legacy_fact_identity(record)
    if isinstance(value, ReportDraft):
        for source in record["sources"]:
            retain_legacy_fact_identity(source)
    # Adding optional scope evidence must not invalidate unchanged historical
    # source/page/report fingerprints merely because the schema acquired it.
    if isinstance(value, ReportSource) and not value.scope_review:
        record.pop("scope_review", None)
    if isinstance(value, ReportSource) and not value.service_month:
        record.pop("service_month", None)
    if isinstance(value, ReportDraft):
        for source in record["sources"]:
            if not source.get("service_month"):
                source.pop("service_month", None)
    if isinstance(value, ReportSource) and not value.pdf_text_blocks:
        record.pop("pdf_text_blocks", None)
    if isinstance(value, ReportSource):
        for field in ("financial_source_review", "financial_page_reviews",
                      "attachment_parent_sha256", "attachment_index",
                      "client_page_include_overrides"):
            if not record.get(field):
                record.pop(field, None)
    if isinstance(value, ReportDraft):
        # Pending preparation is private workflow metadata, not report content
        # or an approval. Cover content changes remain bound by block hashes.
        record.pop("cover_recovery_request", None)
        record.pop("water_draft_review", None)
        if not record.get("omitted_sections"):
            record.pop("omitted_sections", None)
        if not record.get("source_row_reviews"):
            record.pop("source_row_reviews", None)
        if not record.get("source_coverage_receipts"):
            record.pop("source_coverage_receipts", None)
        for block in record["blocks"]:
            if not block.get("contact_layout_receipt"):
                block.pop("contact_layout_receipt", None)
            if not block.get("automatic_workflow_reviews"):
                block.pop("automatic_workflow_reviews", None)
            if not block.get("water_prose_references"):
                block.pop("water_prose_references", None)
            if not block.get("manual_page_order"):
                block.pop("manual_page_order", None)
            if block.get("cover_original") is None:
                block.pop("cover_original", None)
            if not block.get("asset_instances"):
                block.pop("asset_instances", None)
            if not block.get("client_asset_deferrals"):
                block.pop("client_asset_deferrals", None)
        for source in record["sources"]:
            for field in ("financial_source_review", "financial_page_reviews"):
                if not source.get(field):
                    source.pop(field, None)
            if not source.get("pdf_text_blocks"):
                source.pop("pdf_text_blocks", None)
            if not source.get("scope_review"):
                source.pop("scope_review", None)
            # Absent provenance must leave historical draft fingerprints intact.
            if not source.get("attachment_parent_sha256"):
                source.pop("attachment_parent_sha256", None)
            if not source.get("attachment_index"):
                source.pop("attachment_index", None)
            if not source.get("client_page_include_overrides"):
                source.pop("client_page_include_overrides", None)
        for item in record["follow_ups"]:
            if not item.get("update_period"):
                item.pop("update_period", None)
            if not item.get("source_item_ref"):
                item.pop("source_item_ref", None)
    if isinstance(value, ReportFollowUp):
        record = followup_record(value)
    return hashlib.sha256(json.dumps(record, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


STOCK_TEXTS = {
    "cmms_pending": "FacilityOne transition: work-order reporting is pending. Verified monthly counts have not been supplied.",
    "utility_pending": "Utility-rate analysis is pending M&V approval.",
    "mbcx_pending": "ENFRA Connect monitoring-based commissioning reporting is pending implementation.",
    "no_capital": "No Priority Zero recommendations this month.",
    "no_training_hours": "Training hours not provided.",
}

PLACEHOLDER_PHRASES = (
    "should include", "Example:", "Author: Name", "Insert image", "Month Year",
    "X Hours", "CM/PM Pics", "Lunch/Learn", "Team Pics",
)


CAPITAL_DATE_TITLES = {"date", "inspection date", "service date", "reading date", "report date"}
CAPITAL_SOURCE_TITLES = {"source", "provenance", "inspection source", "source document", "source note"}


def capital_table_titles(titles, width=0):
    """Capital headings widened so inspection Date/Source are always shown.

    Missing Date/Source insert directly after Recommendation, ahead of any
    extra design columns (Amount, Remarks, ...): appending them at the end
    would leave the extra values in the Date/Source positions that approval
    reads positionally, corrupting saved rows on load/save.
    """
    result = list(titles)
    normalized = {" ".join(str(title).casefold().split()) for title in result}
    recommendation = next(
        (index for index, title in enumerate(result)
         if " ".join(str(title).casefold().split())
         in {"recommendation", "description", "project"}), None)
    insert_at = recommendation + 1 if recommendation is not None else len(result)
    for title, known in (("Date", CAPITAL_DATE_TITLES), ("Source", CAPITAL_SOURCE_TITLES)):
        if not normalized & known and (not width or len(result) < width):
            result.insert(insert_at, title)
            insert_at += 1
            normalized.add(title.casefold())
    return tuple(result)


def with_capital_date_source(sections):
    """Append Date/Source columns to a capital spec that lacks them.

    A canonical-only spec is also ordered Facility/Priority/Recommendation/
    Date/Source, matching approved-master rows positionally; a design with
    Source before Date would otherwise label each value as the other.
    """
    kinds = (("facility", {"facility", "site", "location"}),
             ("priority", {"priority", "rank"}),
             ("recommendation", {"recommendation", "description", "project"}),
             ("date", CAPITAL_DATE_TITLES), ("source", CAPITAL_SOURCE_TITLES))
    result = []
    for section in sections:
        blocks = []
        for block in section.blocks:
            if block.key == "capital_renewal" and block.columns:
                titles = capital_table_titles(tuple(c.title for c in block.columns))
                if titles != tuple(c.title for c in block.columns):
                    existing = list(block.columns)
                    columns = []
                    for title in titles:
                        match = next((c for c in existing if c.title == title), None)
                        if match is not None:
                            existing.remove(match)
                            columns.append(match)
                        else:
                            columns.append(ColumnSpec(title.casefold(), title))
                    block = replace(block, columns=tuple(columns))
                by_kind = {}
                for column in block.columns:
                    normalized = " ".join(column.title.casefold().split())
                    kind = next((name for name, known in kinds if normalized in known), "")
                    if kind and kind not in by_kind:
                        by_kind[kind] = column
                if len(by_kind) == len(block.columns) == 5:
                    block = replace(block, columns=tuple(by_kind[name] for name, _ in kinds))
            blocks.append(block)
        result.append(replace(section, blocks=tuple(blocks)))
    return tuple(result)


def default_sections() -> tuple[SectionSpec, ...]:
    """The complete skeleton; library profiles only override these definitions."""
    return (
        SectionSpec("organization", "1", "Organizational Chart", (
            BlockSpec("org_chart", "image_page", True),
            BlockSpec("business_hours_workflow", "image_page"),
            BlockSpec("after_hours_workflow", "image_page"),
            BlockSpec("contact_matrix", "image_page", columns=CONTACT_COLUMNS),
        )),
        SectionSpec("activity", "2", "Monthly Activity Summary", (
            BlockSpec("work_orders", "work_order_grid", stock_text_keys=("cmms_pending",)),
            BlockSpec("activity_summary", "rich_text", True),
            BlockSpec("improvements", "image_grid"),
        )),
        SectionSpec("scorecards", "3", "Monthly Scorecards", (
            BlockSpec("utility_analysis", "rich_text"),
            BlockSpec("thermal_capacity", "table", columns=(ColumnSpec("facility", "Facility"), ColumnSpec("service", "Service"), ColumnSpec("capacity", "Capacity", "number"), ColumnSpec("units", "Units"))),
        )),
        SectionSpec("mbcx", "4", "MBCx Reports", (
            BlockSpec("mbcx_status", "rich_text"),
            BlockSpec("mbcx_report", "pdf_pages"),
        )),
        SectionSpec("maintenance", "5", "Maintenance Schedule / In-House Maintenance", (
            BlockSpec("service_calls", "table", stock_text_keys=("cmms_pending",), columns=(
                ColumnSpec("wo", "WO #"), ColumnSpec("finished", "Finish Date", "date"),
                ColumnSpec("area", "Area"), ColumnSpec("task", "Task Code-Description"),
                ColumnSpec("tag", "Tag #"),
            )), BlockSpec("vendor_reports", "pdf_pages"),
        )),
        SectionSpec("subcontractors", "6", "Sub-Contractor Status", (BlockSpec("subcontractor_matrix", "table", columns=(
            ColumnSpec("facility", "Facility"), ColumnSpec("discipline", "Discipline"), ColumnSpec("vendor", "Vendor"),
            ColumnSpec("contact", "Contact"), ColumnSpec("phone", "Phone"), ColumnSpec("msa", "MSA"),
        )),)),
        SectionSpec("water", "7", "Water Treatment Reports", (
            BlockSpec("water_monthly_update", "rich_text"),
            BlockSpec("water_reports", "pdf_pages"),
        )),
        SectionSpec("issues", "8", "Equipment Performance Issues", (BlockSpec("equipment_issues", "rich_text", True), BlockSpec("equipment_issues_evidence", "pdf_pages", False))),
        SectionSpec("capital", "9", "Priority Capital Renewal List", (
            BlockSpec("capital_renewal", "table", columns=(
                ColumnSpec("facility", "Facility"), ColumnSpec("priority", "Priority"), ColumnSpec("recommendation", "Recommendation"),
                ColumnSpec("date", "Date"), ColumnSpec("source", "Source"),
            )),
            BlockSpec("end_of_life", "table", columns=(ColumnSpec("facility", "Facility"), ColumnSpec("asset", "Asset"), ColumnSpec("end_date", "Expected replacement timing"))),
        )),
        SectionSpec("proposals", "10", "Pending & Declined Proposals", (BlockSpec("proposals", "table", columns=(
            ColumnSpec("facility", "Facility"), ColumnSpec("vendor", "Vendor"), ColumnSpec("scope", "Scope"), ColumnSpec("status", "Status"),
        )),)),
        SectionSpec("training", "11", "Training Summary", (BlockSpec("training_summary", "rich_text", True),)),
        SectionSpec("rfi", "G", "RFI Matrix", (BlockSpec("rfi_matrix", "table", columns=(ColumnSpec("facility", "Facility"), ColumnSpec("item", "Requested item"), ColumnSpec("complete", "Status"))),), appendix=True),
    )


def optional_sections() -> tuple[SectionSpec, ...]:
    """Known ENFRA design variants, enabled only by the selected design."""
    return (SectionSpec("accounts_receivable", "", "Accounts Receivable", (
        BlockSpec("accounts_receivable", "table", columns=(ColumnSpec("facility", "Facility"),
                  ColumnSpec("item", "Item"), ColumnSpec("status", "Status"))),
        BlockSpec("accounts_receivable_notes", "rich_text"),
        # Reviewed client-facing statement pages print as uploaded, amounts
        # included; they carry across months until explicitly cleared.
        BlockSpec("accounts_receivable_pdf", "pdf_pages"),
    )),)


def known_sections() -> tuple[SectionSpec, ...]:
    return (*default_sections(), *optional_sections())


def included_sections(sections: tuple[SectionSpec, ...]) -> tuple[SectionSpec, ...]:
    """Renumber ordinary sections in their actual order; preserve appendix IDs."""
    result = []
    number = 0
    for section in sections:
        if not section.included:
            continue
        if not section.appendix:
            number += 1
        result.append(replace(section, number=section.number if section.appendix else str(number)))
    return tuple(result)


def profile_sections(profile: ReportProfile) -> tuple[SectionSpec, ...]:
    """Resolve the saved design independently of last month's report content."""
    overrides, titles = {b.key: b for b in profile.block_overrides}, dict(profile.section_titles)
    block_orders = dict(profile.section_block_order)
    sections = {}
    for section in known_sections():
        if section.key in {s.key for s in optional_sections()} and section.key not in profile.section_order:
            continue
        blocks = {b.key: overrides.get(b.key, b) for b in section.blocks}
        order = block_orders.get(section.key, tuple(blocks))
        if section.key == "water" and order == ("water_reports",):
            # Resolve the exact pre-update schema without rewriting saved history.
            order = ("water_monthly_update", *order)
        if section.key == "mbcx" and "mbcx_report" in order and "mbcx_status" not in order:
            # Older designs stored their explanation and report pages together.
            # Keep their chosen order while making the separate update editable.
            index = order.index("mbcx_report")
            order = (*order[:index], "mbcx_status", *order[index:])
        sections[section.key] = replace(section, title=titles.get(section.key, section.title),
                                        included=section.key not in profile.excluded_sections,
                                        blocks=tuple(blocks[k] for k in order))
    return with_capital_date_source(
        tuple(sections[k] for k in profile.section_order or tuple(sections)))


def display_sections(draft: ReportDraft) -> tuple[SectionSpec, ...]:
    """Keep design numbers for recognized, pinned report designs.

    Count the full design order before applying monthly omissions. Imported
    or unpinned legacy layouts keep their existing contiguous numbering.
    """
    # Private intake explicitly selects the same built-in section skeleton as
    # "standard".  Treat both supported pins alike; unknown built-in names and
    # unpinned legacy designs keep their existing numbering behavior.
    from app.monthly_report_designs import is_master
    if (is_master(draft.profile)
            or draft.profile.template in {"enfra_builtin:monthly_review_v1", "enfra_builtin:standard"}):
        standard = default_sections()
        known = {section.key: section for section in (*standard, *optional_sections())}
        order = draft.profile.section_order or tuple(section.key for section in standard)
        keys = tuple(section.key for section in draft.sections)
        present = set(keys)
        if (len(set(order)) == len(order) and set(order) <= known.keys()
                and keys == tuple(key for key in order if key in present)
                and all(section.appendix == known[section.key].appendix for section in draft.sections)):
            planned = included_sections(tuple(known[key] for key in order))
            numbers = {section.key: section.number for section in planned}
            return tuple(replace(section, number=numbers[section.key]) if not section.appendix else section
                         for section in draft.sections if section.included)
    return included_sections(draft.sections)


def picture_replacement_references(block: ResolvedBlock) -> tuple[str, ...]:
    """Keep explicit native logo placement when replacing its artwork bytes.

    These DOCX item references identify where the logo belongs, not approval
    or provenance for the replacement image. Other pictures keep their existing
    replacement behavior and must not inherit stale source-content links.
    """
    return (tuple(ref for ref in block.references if ref.startswith("docx:"))
            if block.key in ("brand_logo", "client_logo") else ())


def layout_blocks() -> tuple[BlockSpec, ...]:
    """Layout assets use the same versioning and confirmation as section blocks."""
    return (tuple(BlockSpec(key, "image_page") for key in COVER_ASSET_KEYS)
            + (BlockSpec("footer_text", "rich_text"),)
            + tuple(BlockSpec("divider_" + s.key, "image_page") for s in known_sections()))


def used_block_keys(draft: ReportDraft) -> set[str]:
    return (set(COVER_ASSET_KEYS) | {"footer_text"}
            | {b.key for s in included_sections(draft.sections) for b in s.blocks}
            | {"divider_" + s.key for s in included_sections(draft.sections)})


def used_asset_references(draft: ReportDraft) -> set[str]:
    keys = used_block_keys(draft)
    return ({ref for b in draft.blocks if b.key in keys and b.source != "Omit" for ref in b.asset_hashes}
            | {s.divider_asset for s in included_sections(draft.sections) if s.divider_asset})


def used_source_ids(draft: ReportDraft) -> set[str]:
    """Source/page evidence attached to included content, never a saved route.

    Inspect provenance fields rather than serializing human text. Removing a
    section, emptying a table or remembering a source destination does not put
    that source in the generated report.
    """
    references = []
    keys = used_block_keys(draft)
    for block in draft.blocks:
        if block.key not in keys or block.source == "Omit":
            continue
        tables = [t for t in block.extra_tables if any(c.strip() for row in t.rows for c in row)]
        if not (block.text.strip() or block.asset_hashes or block.org_nodes or tables
                or any(c.strip() for row in block.rows for c in row)
                or any(p.text.strip() for p in block.ai_paragraphs)):
            continue
        references.extend(block.references)
        references.extend(t.reference for t in tables)
        references.extend(r for p in block.ai_paragraphs if p.text.strip() for r in p.references)
        references.extend(r for asset, refs in block.asset_provenance
                          if asset in block.asset_hashes for r in refs)
        # Per-picture links are authoritative for duplicate-byte occurrences.
        # Ignore an old occurrence whose image is not at its saved position.
        references.extend(r for index, item in enumerate(block.asset_instances)
                          if index < len(block.asset_hashes)
                          and item.asset == block.asset_hashes[index]
                          for r in item.references)
    sections = {s.key for s in included_sections(draft.sections)}
    references.extend(r for item in draft.follow_ups if item.included
                      and ("issues" if item.category == "issue" else "proposals") in sections
                      for r in item.references)
    # Native narrative, table, AI and page references share source:page:stamp.
    # Routing/history/period receipts are distinct metadata, not evidence.
    parts = [reference.split(":") for reference in references if isinstance(reference, str)]
    return {p[0] for p in parts if len(p) == 3 and p[1].isdigit()}


MAX_REPORT_FILENAME_BYTES = 240


def report_filename(draft: ReportDraft, extension: Literal["docx", "pdf"]) -> str:
    """Use a stable filesystem-safe basename for the paired Word/PDF exports."""
    if extension not in ("docx", "pdf"):
        raise ValueError("Only DOCX or PDF report filename extensions are supported.")
    raw = f"{draft.profile.contract} - {draft.profile.title} {draft.period.label} Monthly Report"
    # A display name must not create a path, response-header line or invalid UTF-8.
    title = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f-\x9f\ud800-\udfff]', "-", raw).strip(" .")
    # Reserve room for .docx for *both* outputs, so Word and PDF share a stem.
    stem_bytes = MAX_REPORT_FILENAME_BYTES - len(".docx")
    if len(title.encode("utf-8")) > stem_bytes:
        digest = hashlib.sha256(raw.encode("utf-8", "backslashreplace")).hexdigest()[:12]
        ending = f" [{digest}] {draft.period.label} Monthly Report"
        budget = stem_bytes - len(ending.encode("utf-8"))
        if budget <= 0:
            raise ValueError("Report period is too long for a safe export filename.")
        prefix = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f-\x9f\ud800-\udfff]', "-",
                        f"{draft.profile.contract} - {draft.profile.title}").strip(" .")
        prefix = prefix.encode("utf-8")[:budget].decode("utf-8", "ignore").rstrip(" .")
        title = prefix + ending
    return f"{title}.{extension}"


def synthetic_profiles() -> tuple[ReportProfile, ...]:
    north = Facility("north", "Demonstration North Facility", ("Demo North",))
    south = Facility("south", "Demonstration South Facility", ("Demo South",))
    return (
        ReportProfile("Demonstration", "individual", "Demonstration Individual Facility", (north,)),
        ReportProfile("Demonstration", "multi_site", "Demonstration Two-Site Group", (north, south), "multi_site"),
        ReportProfile("Demonstration", "regional", "Demonstration Region", (north, south), "regional"),
    )


def synthetic_draft(profile: ReportProfile, period: ReportPeriod) -> ReportDraft:
    # M1 deliberately has no client library. Its content blocks are explicitly
    # marked demo text instead of pretending missing charts/reports are resolved.
    stocks = {"scorecards": "utility_pending", "mbcx": "mbcx_pending", "training": "no_training_hours"}
    sections = tuple(replace(s, blocks=(BlockSpec(
        f"demo_{s.key}", "stock_text" if s.key in stocks else "rich_text", True,
    ),)) for s in default_sections())
    blocks = tuple(ResolvedBlock(s.blocks[0].key, "Stock text" if s.key in stocks else "This month", text=(
        f"Synthetic demonstration — {s.title}. No client information is included. "
        + (STOCK_TEXTS[stocks[s.key]] if s.key in stocks else "This section demonstrates the report layout.")
    )) for s in sections)
    return ReportDraft(profile, period, "ENFRA Asset Management Team", sections, blocks, synthetic=True)
