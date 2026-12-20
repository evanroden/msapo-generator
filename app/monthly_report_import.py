"""Bounded, local DOCX inspection. Imported content never executes or fetches.

Read one XML part/body element or selected image at a time. A Word section is
not a report section: headings, text boxes and section breaks are all retained
as context, and destinations remain suggestions until an operator confirms.
"""

from __future__ import annotations

import hashlib
import posixpath
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile

from defusedxml import ElementTree as ET
from defusedxml.common import DefusedXmlException
from PIL import Image, UnidentifiedImageError
from lxml import etree

from app.image_open import open_image, image_formats_for_suffix
from app.monthly_report_shape_labels import DrawingLabel, collect_drawing_labels
from app.monthly_report_xml_parser import parse_xml_stream
from app.monthly_report_docx import normalize_report_image
from app.monthly_report_model import (
    BlockSpec,
    ColumnSpec,
    ReportDraft,
    ReportPeriod,
    ReportProfile,
    ResolvedBlock,
    known_sections,
    layout_blocks,
    profile_sections,
)

from app.monthly_report_size_limits import limit_bytes as _limit_bytes

MAX_DOCX_BYTES = _limit_bytes("MSAPO_MAX_DOCX_MB", 256)
MAX_EXPANDED_BYTES = _limit_bytes("MSAPO_MAX_DOCX_EXPANDED_MB", 512)
MAX_MEMBER_BYTES = _limit_bytes("MSAPO_MAX_DOCX_MEMBER_MB", 128)
MAX_XML_BYTES = 32 * 1024 * 1024
MAX_XML_TOTAL = 64 * 1024 * 1024
MAX_ITEMS = 6000
MAX_TEXT = 2_000_000
MAX_CELLS = 100_000
MAX_NORMALIZED_BYTES = 60 * 1024 * 1024
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
V = "{urn:schemas-microsoft-com:vml}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_NATIVE_CAPTION_FRAMES = {
    "{http://schemas.microsoft.com/office/word/2010/wordprocessingShape}wsp",
    V + "shape", V + "rect", W + "txbxContent",
}
RASTER = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".heic", ".heif"}


def _cover_unreadable_object_note(element, *, word_section: int, position: int) -> str:
    """Name an unsupported cover object's location and actual XML kind.

    This describes a source occurrence, not a substitute for preserving its
    layout. Never echo textbox content, object names or financial labels.
    """
    boxes = sum(node.tag == W + "txbxContent" for node in element.iter())
    groups = sum(node.tag == V + "group" for node in element.iter())
    vml = sum(node.tag in (V + "shape", V + "rect", V + "roundrect")
              for node in element.iter())
    drawingml = sum(node.tag == A + "graphicData"
                    and not node.get("uri", "").endswith("/picture")
                    for node in element.iter())
    kinds = []
    if boxes:
        kinds.append(f"{boxes} floating Word text box{'es' if boxes != 1 else ''}")
    if groups:
        kinds.append(f"{groups} grouped VML drawing{'s' if groups != 1 else ''}")
    elif vml:
        kinds.append(f"{vml} VML shape{'s' if vml != 1 else ''}")
    if drawingml:
        kinds.append(f"{drawingml} DrawingML shape/group{'s' if drawingml != 1 else ''}")
    if not kinds:
        kinds.append("an unsupported Word drawing")
    return (
        f"Cover body element {position} (Word section {word_section}) contains "
        + ", ".join(kinds)
        + ". Its text and placement are retained in the original, not approved as editable layout. "
        "In Word, export or replace this specific drawing as PNG/JPEG, save "
        "the corrected DOCX, then choose it in Starting report and analyze "
        "again. If offered, an existing saved cover or verified ENFRA "
        "template is a separate, explicitly selected fallback."
    )


class ImportError(ValueError):
    """A bounded, operator-visible import failure."""


@dataclass(frozen=True)
class ImportItem:
    id: str
    kind: str
    part: str
    position: int
    word_section: int
    section: str = ""
    suggested_slot: str = ""
    text: str = ""
    rows: tuple[tuple[str, ...], ...] = ()
    image_part: str = ""
    note: str = ""
    image_width: int = 0
    image_height: int = 0
    image_digest: str = ""
    # Semantic role from explicit caption/alternative text or the same exact
    # identified artwork elsewhere. "logo" keeps an unassigned mark out of
    # the photograph gallery without inventing a company/client role.
    # "header_artwork" records placement without asserting that it is a logo.
    image_role: str = ""
    # Original Word row indices with a single full-width horizontal merge.
    merged_title_rows: tuple[int, ...] = ()
    # Original rows stay intact for source identity and native geometry checks.
    # Only a proved full-width service-call title may precede the real header.
    table_header_row: int = 0
    # Native (row, physical cell, grid column, span, vertical merge) pointers.
    # Metadata is inspection-only; no source row is deleted or rewritten.
    table_cell_refs: tuple[tuple[int, int, int, int, str], ...] = ()
    table_row_roles: tuple[str, ...] = ()
    table_row_groups: tuple[int, ...] = ()
    # Relationship identity is stable within the original source part and
    # must not be replaced with a guessed image/shape role.
    relationship_id: str = ""
    # Review evidence only, never editable geometry.
    drawing_labels: tuple[DrawingLabel, ...] = ()
    table_bold_rows: tuple[int, ...] = ()

    @property
    def label(self) -> str:
        detail = self.text.replace("\n", " ")[:90] or self.image_part or self.note
        return f"{self.id} · {self.kind} · {detail}"


@dataclass(frozen=True)
class DocxInspection:
    sha256: str
    items: tuple[ImportItem, ...]
    title_candidates: tuple[str, ...]
    notices: tuple[str, ...]
    word_sections: int
    revision_view_version: int = 0
    # Physical first-page text, distinct from the broad extraction/title shelf.
    # None is reserved for legacy constructed inspections without page evidence.
    cover_title_candidates: tuple[str, ...] | None = None


@dataclass(frozen=True)
class ImportMapping:
    item_id: str
    slot: str
    # Explicit source column indices; no guessed truncation into template tables.
    columns: tuple[int, ...] = ()
    first_row_header: bool = True


@dataclass(frozen=True)
class MappedImport:
    blocks: tuple[ResolvedBlock, ...]
    overrides: tuple[BlockSpec, ...]
    assets: tuple[tuple[str, bytes], ...]
    mapped_ids: tuple[str, ...]


def report_period_from_title_candidates(titles: tuple[str, ...]) -> tuple[ReportPeriod | None, tuple[str, ...]]:
    """Detect a report month only from explicit cover/title report-period wording.

    A print/signature date is never a report month. Distinct explicit report
    periods are a review conflict, not a last-match-wins decision.
    """
    import calendar
    month_names = {name.casefold(): i for i, name in enumerate(calendar.month_name) if name}
    month_names.update({name[:3].casefold(): i for i, name in enumerate(calendar.month_name)
                        if name and i != 9})
    month_names["sep"] = 9
    month_names["sept"] = 9
    names = "|".join(sorted(map(re.escape, month_names), key=len, reverse=True))
    word_month = re.compile(rf"(?<![A-Za-z])({names})\.?[ ,/-]+(20\d{{2}})(?!\d)", re.I)
    numeric_month = re.compile(r"(?<!\d)(20\d{2})[-/](0?[1-9]|1[0-2])(?!\d)")
    results = set()
    for title in titles:
        # These are title candidates, not a trusted date extraction from any
        # body paragraph. Restrict authority further to report/month headings.
        headline = re.split(r"\b(?:printed|prepared|issued|signed)?\s*Date\s*:", title,
                            maxsplit=1, flags=re.I)[0].strip()
        normalized = re.sub(r"\s+", " ", headline)
        if not (re.search(r"\b(?:monthly\s+(?:report|review)|report(?:ing)?\s+(?:month|period))\b",
                          normalized, re.I)
                or re.search(r"\b(?:month|period)\s+of\b", normalized, re.I)):
            continue
        for match in word_month.finditer(normalized):
            results.add(ReportPeriod(int(match.group(2)),
                                     month_names[match.group(1).casefold()]))
        for match in numeric_month.finditer(normalized):
            results.add(ReportPeriod(int(match.group(1)), int(match.group(2))))
    if len(results) > 1:
        months = ", ".join(p.label for p in sorted(results, key=lambda p: (p.year, p.month)))
        return None, ("Conflicting explicit report-month titles (" + months +
                      "). Review the original cover and select the correct reporting period.",)
    return (next(iter(results)), ()) if results else (None, ())


def _package(path: Path) -> ZipFile:
    from app.monthly_report_upload_limits import byte_limit_label, docx_size_error
    if path.stat().st_size > MAX_DOCX_BYTES:
        raise ImportError(docx_size_error(MAX_DOCX_BYTES))
    try:
        archive = ZipFile(path)
        members = archive.infolist()
        names = [m.filename for m in members]
        if len(names) > 4000 or len(names) != len(set(names)):
            raise ImportError("The DOCX contains too many or duplicate package parts.")
        if any(n.startswith("/") or "\\" in n or ".." in n.split("/") for n in names):
            raise ImportError("The DOCX contains an unsafe package path.")
        if sum(m.file_size for m in members) > MAX_EXPANDED_BYTES:
            raise ImportError(f"Expanded DOCX exceeds the {byte_limit_label(MAX_EXPANDED_BYTES)} limit. "
                              "Use a smaller import copy; the original is unchanged.")
        if any(m.file_size > MAX_MEMBER_BYTES for m in members):
            raise ImportError(f"The DOCX contains an oversized part (per-member limit "
                              f"{byte_limit_label(MAX_MEMBER_BYTES)}). Use a smaller import copy.")
        if any(m.flag_bits & 1 for m in members):
            raise ImportError("The DOCX contains an encrypted part and cannot be inspected safely.")
        xml = [m for m in members if m.filename.endswith((".xml", ".rels"))]
        if any(m.file_size > MAX_XML_BYTES for m in xml):
            raise ImportError(f"DOCX XML exceeds the {byte_limit_label(MAX_XML_BYTES)} per-part "
                              "safe parsing budget. Split the document; the original is unchanged.")
        if sum(m.file_size for m in xml) > MAX_XML_TOTAL:
            raise ImportError(f"DOCX XML exceeds the {byte_limit_label(MAX_XML_TOTAL)} total "
                              "safe parsing budget. Split the document; the original is unchanged.")
        if "word/document.xml" not in names or "[Content_Types].xml" not in names:
            raise ImportError("Choose a valid Word DOCX document.")
        return archive
    except Exception:
        if "archive" in locals():
            archive.close()
        raise


def _resolve(part: str, target: str) -> str:
    decoded = unquote(target)
    url = urlsplit(decoded)
    if url.scheme or url.netloc or url.query or url.fragment or "\\" in decoded or "\x00" in decoded:
        return ""
    resolved = posixpath.normpath(decoded.lstrip("/") if decoded.startswith("/")
                                  else posixpath.join(posixpath.dirname(part), decoded))
    return resolved if not resolved.startswith(("../", "/")) and resolved != ".." else ""


def _relations(archive: ZipFile, part: str) -> dict[str, tuple[str, str]]:
    name = posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")
    if name not in archive.namelist():
        return {}
    with archive.open(name) as source:
        root = parse_xml_stream(source).getroot()
    result = {}
    for rel in root:
        identity = rel.get("Id", "")
        if identity in result:
            raise ImportError("Duplicate relationship identity in DOCX.")
        target = "" if rel.get("TargetMode", "").lower() == "external" else _resolve(part, rel.get("Target", ""))
        result[identity] = (target, rel.get("Type", ""))
    return result


def unfetched_external_content_parts(path):
    """Word parts whose unfetched relationships may have lost content.

    Mirrors the reader's notice predicate exactly: every non-hyperlink
    relationship whose resolved target is empty, whether TargetMode=external
    or an unsafe internal target (traversal, scheme, backslash, null). An
    unsafe internal image relationship is as much missing content as an
    unfetched external one. External hyperlinks carry no package content.
    Reads only the small relationship parts, never the document body.
    """
    parts = set()
    with ZipFile(path) as archive:
        for name in archive.namelist():
            if not name.endswith(".rels"):
                continue
            # word/_rels/document.xml.rels -> word/document.xml
            owner = posixpath.join(posixpath.dirname(posixpath.dirname(name)),
                                   posixpath.basename(name)[:-len(".rels")])
            with archive.open(name) as raw:
                root = parse_xml_stream(raw).getroot()
            for rel in root:
                if rel.get("Type", "").rsplit("/", 1)[-1] == "hyperlink":
                    continue
                if (rel.get("TargetMode", "").lower() == "external"
                        or not _resolve(owner, rel.get("Target", ""))):
                    parts.add(owner)
    return frozenset(parts)


def _controlled_children(parent, target):
    """Direct Word table/row/cell children, including simple SDT containers.

    Do not descend arbitrarily: nested tables are different source objects.
    A content control contributes its own direct children in document order.
    """
    result = []
    for child in parent:
        if child.tag == target:
            result.append(child)
        elif child.tag == W + "sdt":
            content = child.find(W + "sdtContent")
            if content is not None:
                result.extend(_controlled_children(content, target))
    return result


def _controlled_table(element):
    """Recognize only one complete table inside a top-level content control."""
    if element.tag == W + "tbl":
        return element
    if element.tag != W + "sdt":
        return None
    content = element.find(W + "sdtContent")
    if content is None:
        return None
    children = [child for child in content if child.tag in (W + "p", W + "tbl", W + "sdt")]
    if len(children) != 1:
        return None
    return _controlled_table(children[0])


def _visible(element):
    from app.monthly_report_revision_view import current_view
    try:
        normalized = current_view(element)
    except ValueError as exc:
        raise ImportError(str(exc)) from exc
    # Word emits the same drawing twice: modern Choice and legacy Fallback.
    # Prefer the first Choice; keep Fallback when it is the only representation.
    for parent in list(element.iter()):
        if parent.tag == MC + "AlternateContent":
            selected = next((c for c in parent if c.tag == MC + "Choice"), None)
            if selected is None:
                selected = next((c for c in parent if c.tag == MC + "Fallback"), None)
            for child in list(parent):
                if child is not selected:
                    parent.remove(child)
    return normalized


def _remove_page_field_results(element, fields):
    """Strip cached page counters on the inspection copy only."""
    page_fields = {"PAGE", "NUMPAGES", "SECTION", "SECTIONPAGES"}
    def page(instruction):
        words = instruction.strip().split()
        return bool(words and words[0].upper() in page_fields)
    for parent in element.iter():
        for child in list(parent):
            if child.tag == W + "fldSimple" and page(child.get(W + "instr", "")):
                parent.remove(child)
    for node in element.iter():
        if node.tag == W + "fldChar":
            kind = node.get(W + "fldCharType")
            if kind == "begin": fields.append({"instruction": "", "result": False})
            elif kind == "separate" and fields: fields[-1]["result"] = True
            elif kind == "end" and fields: fields.pop()
        elif node.tag == W + "instrText" and fields and not fields[-1]["result"]:
            fields[-1]["instruction"] += node.text or ""
        elif node.tag == W + "t" and any(f["result"] and page(f["instruction"]) for f in fields):
            node.text = ""


_OFF = ("0", "false", "off")
_PLACEHOLDER_NOTE = "Word placeholder prompt only; not report text."


def _not_displayed(element):
    """Content controls that show Word's placeholder prompt, not authored text.

    A control flagged w:showingPlcHdr displays prompt text ("Click or tap
    here to enter text.") until someone fills it in; that prompt is not report
    content. Hidden (w:vanish) runs are deliberately still read: native note
    and qualification safeguards are exercised with hidden source text.
    """
    hidden = set()
    for control in element.iter(W + "sdt"):
        flag = control.find(f"{W}sdtPr/{W}showingPlcHdr")
        content = control.find(W + "sdtContent")
        if (flag is not None and content is not None
                and flag.get(W + "val", "1").casefold() not in _OFF):
            hidden.add(content)
    return hidden


def _has_literal_text(element, exclude=()) -> bool:
    """Whether any w:t outside ``exclude`` holds non-whitespace text."""
    skipped = {id(node) for root in exclude for node in root.iter(W + "t")}
    return any((node.text or "").strip() and id(node) not in skipped
               for node in element.iter(W + "t"))


def _text(element, *, exclude=(), displayed=True) -> str:
    """Text of a Word element in reading order.

    ``displayed=False`` keeps placeholder prompts and invisible characters; it
    exists only to keep ordinal item IDs stable (see callers).
    """
    from app.extracted_text import normalize_extracted_text, word_symbol_text
    if displayed:
        exclude = set(exclude) | _not_displayed(element)

    def visible_nodes(node):
        if node in exclude:
            return
        yield node
        for child in node:
            yield from visible_nodes(child)

    parts = []
    for node in visible_nodes(element) if exclude else element.iter():
        if node.tag == W + "p" and parts and parts[-1] != "\n":
            parts.append("\n")
        elif node.tag == W + "t":
            parts.append(node.text or "")
        elif node.tag in (W + "br", W + "cr"):
            parts.append("\n")
        elif node.tag in (W + "tab", W + "ptab"):
            # A positional (absolute) tab separates words exactly like a tab.
            parts.append("\t")
        elif node.tag == W + "noBreakHyphen":
            parts.append("-")
        elif node.tag == W + "sym":
            parts.append(word_symbol_text(node.get(W + "font", ""), node.get(W + "char", "")))
    text = "".join(parts)
    if displayed:
        text = normalize_extracted_text(text)
    return "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines() if line.strip())


_SECTION_TERMS = {
    "organization": ("organizationalchart", "organizationalstructure",
                     "organizationandoutageprocedures", "outageprocedures", "organizationcontacts",
                     "organizationandcontacts"),
    "activity": ("monthlyactivitysummary", "activitysummary"),
    "scorecards": ("monthlyscorecards",), "mbcx": ("mbcxreports",),
    "maintenance": ("maintenanceschedule", "inhousemaintenance"),
    "subcontractors": ("subcontractorstatus",), "water": ("watertreatmentreports",),
    "issues": ("equipmentperformanceissues",), "capital": ("prioritycapitalrenewallist",),
    "proposals": ("pendingdeclinedproposals", "pendinganddeclinedproposals"),
    "training": ("trainingsummary",), "rfi": ("rfimatrix",),
    "accounts_receivable": ("accountsreceivable", "accountreceivable", "accountsreceivables", "accountreceivables",
                            "accountreceivablesummary", "accountsreceivablesummary"),
}


def heading_fragment(text: str) -> str:
    """Remove ENFRA's adjacent footer from a heading, preserving its trailing title.

    Source XML is never altered. Some floating divider titles share one body
    paragraph with the address line and its current PAGE result.
    """
    lines = []
    for line in text.splitlines():
        if re.search(r"enfrasolutions\.com", line, re.I):
            before, after = re.split(r"enfrasolutions\.com", line, maxsplit=1, flags=re.I)
            address = re.search(r"\d+\s*Galleria\s*Blvd", before, re.I)
            prefix = before[:address.start()] if address else ""
            line = prefix + " " + after
        elif re.fullmatch(r"\s*\d+\s+[^|\n]{3,100}\|\s*(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,}/?\s*", line, re.I):
            continue  # A separate address/website line is page chrome, not a title.
        if line.strip() and not re.fullmatch(r"\s*\d+\s*", line):
            lines.append(line.strip())
    return " ".join(lines)


def _heading(text: str) -> str | None:
    text = heading_fragment(text)
    compact = re.sub(r"[^a-z]", "", text.casefold())
    if "tableofcontents" in compact or text.casefold().count("section") > 2 or len(text) > 250:
        return None
    if re.fullmatch(r"(?:section\s*)?\d*[.\s:–-]*water\s+treatment(?:\s+reports?)?", text.strip(), re.IGNORECASE):
        return "water"
    # A section name mentioned in prose is not a heading. Compatibility
    # Choice/Fallback representations may repeat the same title in one anchor.
    title = re.sub(r"^(?:section|appendix[a-z])", "", compact)
    hits = [key for key, terms in _SECTION_TERMS.items()
            if re.fullmatch("(?:" + "|".join(sorted(terms, key=len, reverse=True)) + ")+", title)]
    if len(hits) == 1:
        return hits[0]
    # Appendix procedure material ("CMMS Access, Workflows, and Procedures",
    # "Maintenance and Repair Strategies & Workflows for Assets") holds the
    # contract's outage workflow diagrams; it belongs with Organization.
    if "workflow" in title and any(term in title for term in ("procedure", "outage", "cmms")):
        return "organization"
    # Unknown numbered headings and common extra sections must not inherit the
    # previous recognized destination (e.g. AR tables becoming capital costs).
    if ((re.match(r"^(?:section\s+)?\d+[.:\s]+[A-Z]", text, re.IGNORECASE) and text.upper() == text)
            or compact == "plumbingandelectricalallowance"):
        return "unmatched"
    return None


def ambiguous_workflow_label(compact: str) -> bool:
    """Both hour labels, or both named procedure titles, require a choice."""
    day = "businesshours" in compact or "daytime" in compact
    night = "afterhours" in compact
    if day or night:
        return day and night
    return ("criticaleventsprotocol" in compact
            and ("outageplan" in compact or "shutdownplan" in compact))


def workflow_slot_for_label(compact: str, *, explicit_only: bool = False) -> str:
    """Use one label rule in both the Word inspector and Starting Report review."""
    if ambiguous_workflow_label(compact):
        return ""
    if "afterhours" in compact:
        return "after_hours_workflow"
    if "businesshours" in compact or "daytime" in compact:
        return "business_hours_workflow"
    if not explicit_only:
        if "criticalevent" in compact:
            return "after_hours_workflow"
        if "shutdown" in compact or "outage" in compact:
            return "business_hours_workflow"
    return ""


def workflow_picture_captions(items):
    """Associate an outage caption with its own adjacent body picture occurrence.

    Do not borrow a heading across a Word section, table, other picture,
    header/footer or physical paragraph gap. Multiple pictures sharing the
    same caption require explicit choices rather than a guessed order.
    A blank slot in this mapping denotes ambiguous evidence, not absence.
    """
    images_per_unit = defaultdict(int)
    for item in items:
        if item.kind == "image":
            images_per_unit[(item.part, item.word_section, item.position)] += 1
    remaining = images_per_unit.copy()
    caption = None
    result = {}
    for item in items:
        if item.kind == "text" and item.text.strip():
            caption = item
            continue
        if item.kind != "image":
            if item.kind != "native_layout":
                caption = None
            continue
        if (caption is not None and item.part == caption.part == "word/document.xml"
                and item.word_section == caption.word_section
                and item.section in ("", "cover", "other", "organization")
                and 0 <= item.position - caption.position <= 1
                and not item.image_role
                and item.suggested_slot not in ("contact_matrix", "brand_logo", "client_logo")
                and not item.suggested_slot.startswith("divider_")):
            compact = re.sub(r"[^a-z]", "", caption.text.casefold())
            slot = workflow_slot_for_label(compact)
            ambiguous = ambiguous_workflow_label(compact)
            if slot or ambiguous:
                multiple = images_per_unit[(item.part, item.word_section, item.position)] > 1
                result[item.id] = ("" if ambiguous or multiple else slot, caption.id)
        # A caption may name several occurrences in one physical paragraph,
        # but is consumed after its final image and cannot leak to the next.
        unit = (item.part, item.word_section, item.position)
        remaining[unit] -= 1
        if not remaining[unit]:
            caption = None
    return result


def _suggest(kind: str, text: str, section: str, *, heading: bool = False, part: str = "") -> str:
    compact = re.sub(r"[^a-z]", "", text.casefold())
    if kind == "image":
        if part.startswith("word/header"):
            return ""  # Placement alone does not identify a company's mark.
        if heading and section not in ("", "unmatched"):
            return "divider_" + section
        # Procedure pages are often titled "Outage (Shut-Down) Plan" or
        # "Critical Events Protocol" with no literal business/after-hours
        # wording. These suggestions are only defaults the review still shows.
        if ambiguous_workflow_label(compact):
            return ""
        explicit = workflow_slot_for_label(compact, explicit_only=True)
        if explicit:
            return explicit
        if "contact" in compact:
            return "contact_matrix"
        inferred = workflow_slot_for_label(compact)
        if inferred:
            return inferred
        return {"organization": "org_chart", "activity": "improvements", "mbcx": "mbcx_report",
                "maintenance": "vendor_reports", "water": "water_reports", "issues": "equipment_issues_evidence"}.get(section, "cover_photo" if not section else "")
    if kind == "table":
        if section in ("", "unmatched"):
            return ""
        return {"organization": "contact_matrix", "activity": "work_orders", "scorecards": "thermal_capacity",
                "maintenance": "service_calls", "subcontractors": "subcontractor_matrix", "capital": "capital_renewal",
                "proposals": "proposals", "rfi": "rfi_matrix", "accounts_receivable": "accounts_receivable"}.get(section, "")
    if heading:
        return ""
    if part.startswith("word/footer"):
        return "footer_text"
    return {"activity": "activity_summary", "scorecards": "utility_analysis", "issues": "equipment_issues",
            "training": "training_summary", "accounts_receivable": "accounts_receivable_notes"}.get(section, "")


def _logo_label_role(text):
    """Read an explicit artwork label, never a filename or a size guess.

    A photograph may include a company sign. Mentioning that sign in its
    caption is not a statement that the photograph itself is a logo.
    """
    text = text.strip()
    if (not text or len(text) > 140 or len(text.split()) > 16
            or re.search(r"\b(?:photo(?:graph)?s?|picture|building|shows?|showing|depicts?)\b", text, re.I)
            or not re.search(r"\b(?:logo|wordmark|brand\s+mark)\b", text, re.I)):
        return ""
    if re.search(r"\b(?:client|customer)\b", text, re.I):
        return "client_logo"
    if re.search(r"\b(?:enfra|company|corporate|brand)\b", text, re.I):
        return "brand_logo"
    return "logo"  # The mark is identified, but its owner/slot is not.


def is_logo_artwork(item):
    """An identified mark cannot be offered or accepted as a cover photo."""
    return item.kind == "image" and (item.image_role in ("logo", "brand_logo", "client_logo")
                                     or item.suggested_slot in ("brand_logo", "client_logo"))


def is_header_artwork(item):
    """Unidentified header art (and exact cover copies) is not a photograph."""
    return item.kind == "image" and item.image_role == "header_artwork"


def _classify_logo_items(items, *, native_frame_text=None, native_frame_image_ids=()):
    """Bind short caption labels and repeated exact artwork to their roles.

    Captions can precede or follow pictures. Infer that convention only from
    unambiguous neighboring captions in the same physical Word section;
    otherwise leave an ambiguous mark unassigned and recoverable.
    """
    positions, roles = defaultdict(list), defaultdict(set)
    for index, item in enumerate(items):
        positions[(item.part, item.word_section, item.position)].append(index)
        if item.kind == "image":
            role = item.image_role or (item.suggested_slot if item.suggested_slot in ("brand_logo", "client_logo") else "")
            if role:
                roles[index].add(role)
    labels, directions = [], defaultdict(set)
    for item in items:
        # Header/footer parts retain the last body's semantic section during
        # inspection, but their explicit labels belong to their own artwork.
        if (item.kind != "text" or (item.section not in ("", "cover")
                                   and not item.part.startswith(("word/header", "word/footer")))):
            continue
        # Text inside native frames belongs to that frame, not every image in
        # this paragraph or a neighboring paragraph. Closed-frame evidence is
        # applied by exact occurrence separately, never via digest propagation.
        caption = (native_frame_text or {}).get(
            (item.part, item.word_section, item.position), item.text)
        role = _logo_label_role(caption)
        if not role:
            continue
        scope = (item.part, item.word_section)
        adjacent = {delta: tuple(index for index in positions.get((*scope, item.position + delta), ())
                                 if items[index].kind == "image" and items[index].id not in native_frame_image_ids)
                    for delta in (-1, 0, 1)}
        if adjacent[0]:
            for index in adjacent[0]:
                roles[index].add(role if len(adjacent[0]) == 1 else "logo")
            continue
        if bool(adjacent[-1]) != bool(adjacent[1]):
            directions[scope].add(-1 if adjacent[-1] else 1)
        labels.append((scope, adjacent, role))
    for scope, adjacent, role in labels:
        sides = [delta for delta in (-1, 1) if adjacent[delta]]
        if len(sides) == 2 and len(directions[scope]) == 1:
            sides = list(directions[scope])
        certain = len(sides) == 1 and len(adjacent[sides[0]]) == 1
        for delta in sides:
            for index in adjacent[delta]:
                roles[index].add(role if certain else "logo")
    digest_roles = defaultdict(set)
    for index, choices in roles.items():
        item = items[index]
        if item.image_digest:
            digest_roles[item.image_digest].update(choices)
    result = []
    for index, item in enumerate(items):
        # Exact bytes corroborate an unlabelled cover mark. They do not own
        # another section's independently mapped chart/page occurrence.
        choices = set(roles[index]) if item.kind == "image" else set()
        if item.kind == "image" and item.section in ("", "cover"):
            choices.update(digest_roles[item.image_digest])
        concrete = choices.intersection(("brand_logo", "client_logo"))
        role = (next(iter(concrete)) if len(concrete) == 1 else
                "logo" if choices - {"header_artwork"} else
                "header_artwork" if choices else "")
        if role:
            item = replace(item, image_role=role,
                           suggested_slot=role if role in ("brand_logo", "client_logo") else "")
        result.append(item)
    return result


def _is_native_divider_background(element, text=""):
    """Recognize ENFRA's geometric divider, never an ordinary full-page photo.

    Geometry alone is insufficient: a vendor scan can also fill a page. Native
    dividers carry the lime/green shape palette and only a heading or numerals.
    """
    text = text + " " + _text(element)
    from app.monthly_report_native_design import mint_divider_background
    if mint_divider_background(element, text):
        return True
    if any(char.isalpha() and not char.isascii() for char in text):
        return False
    if any(node.tag in (W + "object", W + "altChunk")
           or node.tag.endswith("}relIds") or node.tag.endswith("}OLEObject")
           for node in element.iter()):
        return False
    remaining = re.sub(r"[^a-z]", "", text.casefold())
    for term in sorted({term for terms in _SECTION_TERMS.values() for term in terms}, key=len, reverse=True):
        remaining = remaining.replace(term, "")
    if remaining.replace("section", ""):
        return False
    colors = {node.get("val", "").casefold() for node in element.iter(A + "srgbClr")}
    for node in element.iter():
        fill = node.get("fillcolor", "").lower()
        colors.update(re.findall(r"#([0-9a-f]{6})", fill))
    if not colors.intersection({"d6ef4b", "d5ee4a", "d4ed49", "d3ec48"}) or not colors.intersection({"547e7e", "557f7f", "527c7c", "537d7d"}):
        return False
    wp = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
    if any(extent is not None and int(extent.get("cx", "0")) > 6_000_000
               and int(extent.get("cy", "0")) > 6_000_000
               and any(node.tag == A + "blip" for node in anchor.iter())
               for anchor in element.iter(wp + "anchor")
               for extent in (anchor.find(wp + "extent"),)):
        return True
    # Older Word exports express the same page-backed divider as a VML group.
    # Require physical page coordinates, the ENFRA two-colour palette and no
    # uninspected text or embedded object inside the grouped artwork.
    if any(node.tag == A + "t"
           or (node.tag == V + "textpath" and node.get("string", "").strip())
           for node in element.iter()):
        return False
    for group in element.iter(V + "group"):
        style = dict(part.strip().lower().split(":", 1) for part in group.get("style", "").split(";") if ":" in part)
        if (style.get("position") != "absolute"
                or style.get("mso-position-horizontal-relative") != "page"
                or style.get("mso-position-vertical-relative") != "page"
                or not any(node.tag == V + "imagedata" and node.get(R + "id") for node in group.iter())):
            continue
        def points(value):
            match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(pt|in)", value)
            return float(match[1]) * (72 if match[2] == "in" else 1) if match else 0
        if all(470 < points(style.get(axis, "")) < 1600 for axis in ("width", "height")):
            return True
    return False


def _service_call_title_band(element, rows, section):
    """Recognize one explicit title + canonical header, never infer from data."""
    if section != "maintenance" or len(rows) < 2:
        return False
    compact = lambda value: re.sub(r"[^a-z0-9]", "", value.casefold())
    if compact(rows[0][0]) not in ("servicecalls", "clientservicecalls"):
        return False
    headers = tuple(compact(value) for value in rows[1])
    if headers[:5] != ("wo", "finishdate", "area", "taskcodedescription", "tag"):
        return False
    # Additional explicitly financial columns still go through the existing
    # price gate. Unknown/custom schemas stay in their ordinary review path.
    if any(value not in ("cost", "unitprice", "amount") for value in headers[5:]):
        return False
    width = len(headers)
    native_rows = _controlled_children(element, W + "tr")
    if len(native_rows) < 2:
        return False
    title_cells = _controlled_children(native_rows[0], W + "tc")
    header_cells = _controlled_children(native_rows[1], W + "tc")
    if len(title_cells) != 1 or len(header_cells) != width:
        return False
    span = title_cells[0].find(f"{W}tcPr/{W}gridSpan")
    if span is None or span.get(W + "val") != str(width):
        return False
    for row in native_rows[:2]:
        if any(node.tag in (W + "gridBefore", W + "gridAfter", W + "vMerge",
                            W + "drawing", W + "pict", W + "txbxContent") for node in row.iter()):
            return False
        if any(node is not element for node in row.iter(W + "tbl")):
            return False
    return all(cell.find(f"{W}tcPr/{W}gridSpan") is None for cell in header_cells)


def inspect_docx(path: Path) -> DocxInspection:
    """No python-docx object model or whole-archive extraction for large inputs."""
    digest = hashlib.sha256()
    with path.open("rb") as raw:
        for chunk in iter(lambda: raw.read(1024 * 1024), b""):
            digest.update(chunk)
    items, titles, notices = [], [], []
    cover_titles, cover_open = [], True
    background_positions = []
    mint_background_positions = set()
    alternate_positions = set()
    frame_client_logo_ids = set()
    native_frame_text = {}
    native_frame_image_ids = set()
    revision_changes = comment_changes = 0
    content_slot = ""
    note_owners = {}
    checked_attachments = {}
    attachment_preview_parts = set()
    word_section, section, text_total, cell_total = 1, "", 0, 0
    primary_item_count = 0
    toc_section = 0
    toc_headings = set()

    def add(kind, part, position, *, item_id=None, **kwargs):
        nonlocal text_total, cell_total, primary_item_count
        text_total += len(kwargs.get("text", "")) + sum(len(c) for row in kwargs.get("rows", ()) for c in row)
        cell_total += sum(len(row) for row in kwargs.get("rows", ()))
        if len(items) >= MAX_ITEMS or text_total > MAX_TEXT or cell_total > MAX_CELLS:
            raise ImportError("Document exceeds the item/text/table review budget. Split it and retry; nothing was saved.")
        if item_id is None:
            primary_item_count += 1
            item_id = f"item-{primary_item_count:04d}"
        items.append(ImportItem(item_id, kind, part, position, word_section, section, **kwargs))
        return item_id

    try:
        with _package(path) as archive:
            names = set(archive.namelist())
            image_metadata = {}
            revision_removed_images = set()
            vector_support = {}
            def supported_image(target):
                suffix = Path(target).suffix.lower()
                if suffix in RASTER:
                    return True
                if suffix not in {".emf", ".wmf"}:
                    return False
                if target not in vector_support:
                    from app.monthly_report_metafiles import supported_metafile
                    vector_support[target] = (archive.getinfo(target).file_size <= 30 * 1024 * 1024
                                              and supported_metafile(archive.read(target), suffix))
                return vector_support[target]

            def metadata(target):
                if target not in image_metadata:
                    with archive.open(target) as stream:
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    width, height = 0, 0
                    try:
                        with archive.open(target) as stream, open_image(stream, formats=image_formats_for_suffix(Path(target).suffix, word_media=True)) as picture:
                            width, height = picture.size  # Header only; no raster decode.
                    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
                        pass
                    image_metadata[target] = {"image_width": width, "image_height": height, "image_digest": digest}
                return image_metadata[target]
            rels = _relations(archive, "word/document.xml")
            parts = ["word/document.xml"]
            parts += sorted({target for target, kind in rels.values() if target in names and kind.rsplit("/", 1)[-1] in ("header", "footer", "footnotes", "endnotes")})
            risky = [n for n in names if n.startswith("word/embeddings/") or "vbaproject" in n.casefold()]
            if risky:
                notices.append(f"{len(risky)} embedded object/macro parts were not opened or executed.")
            for part in parts:
                relations = _relations(archive, part)
                # External hyperlinks carry no package content. Only linked
                # payloads (images, objects) were never fetched and may be
                # missing content, so only they raise a reading notice.
                external = sum(not target and kind.rsplit("/", 1)[-1] != "hyperlink"
                               for target, kind in relations.values())
                if external:
                    notices.append(f"{part}: {external} external or unsafe relationships were not fetched.")
                stack, position, nodes = [], 0, 0
                heading_fragments = []
                heading_positions = []
                page_fields = []
                with archive.open(part) as source:
                    events = ET.iterparse(source, events=("start", "end"), forbid_dtd=True)
                    for event, element in events:
                        if event == "start":
                            stack.append(element)
                            nodes += 1
                            if len(stack) > 100 or nodes > 1_000_000:
                                raise ImportError("DOCX XML complexity exceeds the parsing budget.")
                            continue
                        parent = stack[-2] if len(stack) > 1 else None
                        is_unit = parent is not None and parent.tag in (W + "body", W + "hdr", W + "ftr", W + "footnote", W + "endnote")
                        if is_unit:
                            position += 1
                            first_item = len(items)
                            # A manual or rendered Word page break is a physical
                            # boundary, even if the next page has no section heading.
                            # Text in the break's own unit is not authoritative:
                            # it may combine content from both sides of the break.
                            page_break = (part == "word/document.xml" and any(
                                (node.tag == W + "br" and node.get(W + "type") == "page")
                                or node.tag == W + "lastRenderedPageBreak"
                                for node in element.iter()))
                            from app.monthly_report_native_design import equivalent_native_alternatives
                            def image_identity(identity):
                                target, kind = relations.get(identity, ("", ""))
                                if (target not in names or not kind.endswith("/image")
                                        or not target.startswith("word/media/")
                                        or archive.getinfo(target).file_size > 30 * 1024 * 1024):
                                    return None
                                return metadata(target)["image_digest"]
                            alternatives_equivalent = equivalent_native_alternatives(element, image_identity)
                            from app.monthly_report_native_logo_roles import client_logo_frame_pictures
                            has_native_frame = any(node.tag in _NATIVE_CAPTION_FRAMES
                                                   for node in element.iter())
                            cover_native_frame = (has_native_frame and part == "word/document.xml"
                                                  and word_section == 1 and section in ("", "cover"))
                            frame_client_pictures = (client_logo_frame_pictures(element, image_identity, _logo_label_role)
                                if cover_native_frame else set())
                            old_pictures = {relations.get(node.get(R + "embed") or node.get(R + "id"), ("", ""))[0]
                                            for node in element.iter() if node.tag in (A + "blip", V + "imagedata")}
                            # Capture before final-view normalization removes revision XML.
                            # Conservatively omit emphasis for the entire source unit.
                            emphasis_revision = any(node.tag in {W + name for name in (
                                'del', 'ins', 'moveFrom', 'moveTo', 'rPrChange',
                                'trPrChange', 'tcPrChange', 'tblPrChange')}
                                for node in element.iter())
                            normalized = _visible(element)
                            if normalized.revisions:
                                current_pictures = {relations.get(node.get(R + "embed") or node.get(R + "id"), ("", ""))[0]
                                                    for node in element.iter() if node.tag in (A + "blip", V + "imagedata")}
                                revision_removed_images.update(old_pictures - current_pictures)
                            revision_changes += normalized.revisions
                            comment_changes += normalized.comments
                            if part.startswith(("word/header", "word/footer")):
                                _remove_page_field_results(element, page_fields)
                            text = _text(element)
                            table_element = _controlled_table(element)
                            # Some Word producers emit text frames without the
                            # DrawingML/VML wrappers inventoried below. Their labels
                            # are layout evidence, not ordinary narrative or headings.
                            standalone_frame = (table_element is None
                                and any(node.tag == W + "txbxContent" for node in element.iter())
                                and not any(node.tag in (V + "group", V + "shape", V + "rect")
                                    or (node.tag == A + "graphicData"
                                        and not node.get("uri", "").endswith("/picture"))
                                    for node in element.iter()))
                            # Generic captions may use only text outside native frame
                            # subtrees. Inner labels belong to their own occurrences.
                            frame_nodes = ({node for node in element.iter() if node.tag in _NATIVE_CAPTION_FRAMES}
                                if cover_native_frame else set())
                            # A plain VML picture is not a text-frame picture.
                            # Exclude only pictures actually inside text boxes.
                            frame_image_nodes = {node for frame_node in frame_nodes
                                if frame_node.tag == W + "txbxContent"
                                for node in frame_node.iter() if node.tag in (A + "blip", V + "imagedata")}
                            caption_text = _text(element, exclude=frame_nodes) if frame_nodes else text
                            if cover_native_frame:
                                native_frame_text[(part, word_section, position)] = caption_text
                            source_note = ""
                            if part in ("word/footnotes.xml", "word/endnotes.xml"):
                                kind = "footnote" if "footnotes" in part else "endnote"
                                identity = parent.get(W + "id", "") if parent is not None else element.get(W + "id", "")
                                section, content_slot = note_owners.get((kind, identity), ("unmatched", ""))
                                source_note = kind + ":" + identity
                            detected = None
                            if standalone_frame:
                                heading_fragments = []
                                heading_positions = []
                            if part == "word/document.xml" and table_element is None and not standalone_frame:
                                if "tableofcontents" in re.sub(r"[^a-z]", "", text.casefold()):
                                    toc_section, section, heading_fragments = word_section, "", []
                                    heading_positions = []
                                    toc_headings = set()
                                style = element.find(f"{W}pPr/{W}pStyle")
                                candidate = _heading(text)
                                if (word_section == toc_section and style is not None
                                        and style.get(W + "val", "").casefold().startswith("heading")
                                        and candidate and (candidate in toc_headings or not toc_headings
                                                           or not re.match(r"section\s+\d", text, re.IGNORECASE))):
                                    toc_section = 0
                                detected = _heading(text) if word_section != toc_section else None
                                if word_section == toc_section:
                                    compact = re.sub(r"[^a-z]", "", text.casefold())
                                    toc_headings.update(key for key, terms in _SECTION_TERMS.items() if any(term in compact for term in terms))
                                    heading_fragments = []
                                    heading_positions = []
                                elif heading_fragment(text) and len(heading_fragment(text)) < 100:
                                    fragment = heading_fragment(text)
                                    if not detected or detected == "unmatched":
                                        # Test the shortest adjoining title first. Older body
                                        # prose in the three-fragment window is not part of it.
                                        for count in range(1, len(heading_fragments) + 1):
                                            combined = _heading(" ".join([*heading_fragments[-count:], fragment]))
                                            if combined not in (None, "unmatched"):
                                                detected = combined
                                                positions = set(heading_positions[-count:])
                                                for index, previous in enumerate(items):
                                                    if previous.part == part and previous.position in positions:
                                                        items[index] = replace(previous, section=combined,
                                                                               suggested_slot="divider_" + combined if previous.kind == "image" else "",
                                                                               note=previous.note if (previous.part, previous.position) in alternate_positions else "Native section heading")
                                                break
                                    heading_positions = [*heading_positions, position][-3:]
                                    heading_fragments = [*heading_fragments, fragment][-3:]
                                elif text:
                                    heading_fragments = []
                                    heading_positions = []
                            if detected:
                                if detected != "unmatched":
                                    source_note = "Native section heading"
                                section = detected
                                content_slot = ""
                            compact_text = "" if standalone_frame else re.sub(r"[^a-z]", "", text.casefold())
                            if section == "activity":
                                if (compact_text in ("workorderstatus", "pmstatus")
                                        or re.fullmatch(
                                            r"\s*(?:work\s*order|pm)\s*status\s*[-–—:]?\s*"
                                            r"(?:location|site)\s*#?\s*(?:\d+|[a-z])\s*[:.]?\s*",
                                            text, re.I)):
                                    content_slot = "work_orders"
                                elif compact_text == "activitysummary":
                                    content_slot = "activity_summary"
                                elif "improvementhighlights" in compact_text:
                                    content_slot = "improvements"
                            elif section == "capital" and "assetendofusefullifeschedule" in compact_text:
                                content_slot = "end_of_life"
                            if detected and detected != "unmatched":
                                heading_fragments = []
                                heading_positions = []
                            if part == "word/document.xml":
                                for kind in ("footnote", "endnote"):
                                    for reference in element.iter(W + kind + "Reference"):
                                        note_owners[(kind, reference.get(W + "id", ""))] = (section, content_slot)
                            picture_table = table_element is not None and section == "activity" and content_slot == "improvements" and any(
                                node.tag in (A + "blip", V + "imagedata") for node in element.iter())
                            parents = {child: parent for parent in element.iter() for child in parent}
                            try:
                                drawing_labels = collect_drawing_labels(
                                    element, part=part, position=position, word_section=word_section
                                ) if (has_native_frame or any(
                                    node.tag in (A + "t", V + "group", W + "object")
                                    or (node.tag == A + "graphicData"
                                        and not node.get("uri", "").endswith("/picture"))
                                    for node in element.iter())) else ()
                            except ValueError as exc:
                                raise ImportError(str(exc)) from exc
                            # Source labels do not establish native drawing editability.
                            drawing_text = "\n".join(label.text for label in drawing_labels
                                                     if label.source == "drawing_text")
                            from app.monthly_report_native_design import mint_divider_background
                            if (part == "word/document.xml" and _is_native_divider_background(element, text)
                                    and (alternatives_equivalent or not mint_divider_background(element, text))):
                                background_positions.append((position, word_section))
                                if mint_divider_background(element, text):
                                    mint_background_positions.add((position, word_section))
                            if table_element is not None:
                                from app.monthly_report_docx_tables import native_grid
                                # Word allows full data tables nested inside cells. The
                                # parent is a layout container, not a flattened child
                                # grid: keep it in review and expose every descendant
                                # as its own stable, independently editable occurrence.
                                table_ids = {}
                                child_counts = defaultdict(int)
                                for native_table in table_element.iter(W + "tbl"):
                                    ancestor = parents.get(native_table)
                                    while ancestor is not None and ancestor.tag != W + "tbl":
                                        ancestor = parents.get(ancestor)
                                    parent_id = table_ids.get(ancestor, "")
                                    if parent_id:
                                        child_counts[parent_id] += 1
                                    nested_id = (f"{parent_id}-nested-{child_counts[parent_id]:03d}"
                                                 if parent_id else None)
                                    # Rows and cells may sit inside simple content controls.
                                    grid = native_grid(native_table, text_of=_text, error_type=ImportError,
                                                       children=_controlled_children)
                                    direct_text = _text(native_table, exclude=set(grid.descendants))
                                    # Graphics inside a child do not silently make
                                    # the parent editable, or vice versa.
                                    complex_table = any(
                                        node.tag in (W + "txbxContent", V + "group")
                                        or (node.tag == A + "graphicData"
                                            and not node.get("uri", "").endswith("/picture"))
                                        for node in native_table.iter())
                                    if grid.descendants:
                                        recorded = add("unsupported", part, position,
                                            item_id=nested_id, text=direct_text,
                                            note="Native Word table contains nested table grids. "
                                                 "Keep the parent layout in source-page review; "
                                                 "its child grids are inventoried separately for explicit "
                                                 "editable mapping. Do not flatten child cells into this table.")
                                    elif complex_table:
                                        recorded = add("unsupported", part, position,
                                            item_id=nested_id, text=direct_text,
                                            drawing_labels=drawing_labels if native_table is element else (),
                                            note="Word table contains text boxes or unsupported drawings and needs manual layout review. "
                                                 "Retain its source page or add a reviewed replacement; extracted text does not preserve the layout.")
                                    elif grid.rows and (native_table is not table_element or not picture_table):
                                        from app.monthly_report_word_table_bands import word_table_geometry, explicit_bold_rows
                                        try:
                                            geometry = word_table_geometry(native_table, grid.rows)
                                        except ValueError as exc:
                                            raise ImportError("Table is too wide or malformed to review safely.") from exc
                                        # The physical grid also counts gridAfter and tblGrid columns.
                                        width = max(len(grid.rows[0]), geometry.width)
                                        rows = tuple(row + ("",) * (width - len(row)) for row in grid.rows)
                                        title_band = _service_call_title_band(native_table, rows, section)
                                        recorded = add("table", part, position, item_id=nested_id,
                                            rows=rows, table_header_row=1 if title_band else 0,
                                            table_cell_refs=geometry.cell_refs,
                                            table_row_roles=geometry.row_roles,
                                            table_row_groups=geometry.row_groups,
                                            table_bold_rows=(() if emphasis_revision else
                                                explicit_bold_rows(native_table, children=_controlled_children)),
                                            suggested_slot=content_slot or _suggest("table", direct_text, section),
                                            merged_title_rows=tuple(index for index, count in grid.full_width_bands
                                                                    if width >= 2 and count == width),
                                            note=("Nested Word table; confirm its own headers, columns and parent layout."
                                                  if parent_id else
                                                  "Merged cells retain text in the first column of their span. Confirm headers and columns."))
                                        if title_band:
                                            add("text", part, position, item_id=recorded + "-title",
                                                text=rows[0][0], suggested_slot="service_calls",
                                                note="Native table title")
                                    else:
                                        # A picture-only Word table was already exposed
                                        # through independently inventoried image nodes.
                                        # It has no nested grid that can disappear here.
                                        continue
                                    table_ids[native_table] = recorded
                            elif element.tag == W + "sdt" and any(node.tag == W + "tbl" for node in element.iter()):
                                add("unsupported", part, position, text=text,
                                    note="Word content control contains mixed or multiple table blocks. "
                                         "Keep the native source for review; do not flatten its cells into prose.")
                            elif standalone_frame:
                                note = ("Word text frame needs manual layout review. Preserve and review its complete page "
                                        "or add a reviewed replacement; extracted labels do not preserve the layout.")
                                if part == "word/document.xml" and word_section <= 2 and section in ("", "cover"):
                                    note += " " + _cover_unreadable_object_note(
                                        element, word_section=word_section, position=position)
                                add("unsupported", part, position, text=text, note=note,
                                    drawing_labels=drawing_labels)
                            elif text or _text(element, displayed=False):
                                # A floating Word textbox has separate layout/review
                                # ownership. Do not also offer its words as ordinary
                                # editable paragraph text. Keep actual outside prose.
                                # Native cover/title and header/footer handling has
                                # its own source geometry and stays unchanged.
                                ordinary_text = text
                                ordinary_exclude = ()
                                if (element.tag == W + "p" and part == "word/document.xml"
                                        and not cover_native_frame and not detected):
                                    frames = {node for node in element.iter(W + "txbxContent")}
                                    if frames:
                                        from app.monthly_report_native_design import native_layout_role
                                        # Reuse the existing closed-shape proof. A
                                        # verified editable frame retains ordinary
                                        # prose. Contents furniture retains its
                                        # text in the native-layout occurrence,
                                        # not a duplicate editable body item.
                                        text_role = (native_layout_role(
                                            element, text, part=part, section=section,
                                            word_section=word_section
                                        ) if alternatives_equivalent else "")
                                        if text_role != "Editable native text frames":
                                            ordinary_exclude = frames
                                            ordinary_text = _text(element, exclude=frames)
                                # Item membership follows the rule sources cached
                                # before symbol/placeholder reading were read with:
                                # a paragraph is an item iff a w:t holds text.
                                # Saved reviews store one text per item, and
                                # several workflows refuse a source whose fresh
                                # inventory length differs, so a paragraph that
                                # holds only a symbol or hyphen gains no item.
                                listed = _has_literal_text(element, ordinary_exclude)
                                prompt_text = ("" if ordinary_text or not listed else
                                               _text(element, exclude=ordinary_exclude, displayed=False))
                                if not listed:
                                    pass
                                elif prompt_text:
                                    # Only a placeholder prompt or invisible
                                    # characters: keep the item where it always
                                    # was, with no suggested slot, so it is listed
                                    # but not carried into the report.
                                    add("text", part, position, text=prompt_text,
                                        note=_PLACEHOLDER_NOTE, suggested_slot="")
                                elif ordinary_text:
                                    caption_style = element.find("./" + W + "pPr/" + W + "pStyle")
                                    role_note = ("Native Capital artwork caption" if not source_note
                                        and part == "word/document.xml" and section == "capital"
                                        and caption_style is not None
                                        and caption_style.get(W + "val") == "Caption" else source_note)
                                    add("text", part, position, text=ordinary_text, note=role_note,
                                        suggested_slot=(content_slot if content_slot and not detected else
                                                        _suggest("text", ordinary_text, section,
                                                                 heading=bool(detected), part=part)))
                                    if part == "word/document.xml" and not section and len(titles) < 12:
                                        titles.extend(line for line in ordinary_text.splitlines()
                                                      if 3 < len(line) < 180 and line not in titles)
                            attachment_id = ""
                            if part == "word/document.xml" and element.find(".//" + W + "object") is not None:
                                from app.monthly_report_embedded_sources import standalone_attachment
                                attachment_id = standalone_attachment(
                                    archive, element, relations, checked_attachments, attachment_preview_parts)
                                if attachment_id:
                                    add("source_attachment", part, position, relationship_id=attachment_id,
                                        note="Standalone attached file, not report artwork. Reviewed through source intake.")
                                    # The preview inside the object is not independently placed artwork.
                                    element.clear()
                                    parent.remove(element)
                                    stack.pop()
                                    continue
                            image_nodes = [e for e in element.iter() if e.tag in (A + "blip", V + "imagedata")]
                            outside_images = [picture for picture in image_nodes if picture not in frame_image_nodes]
                            image_occurrences = {}
                            for node in image_nodes:
                                rid = node.get(R + "embed") or node.get(R + "id") or node.get(R + "link") or ""
                                target, kind = relations.get(rid, ("", ""))
                                safe = target in names and kind.endswith("/image") and target.startswith("word/media/")
                                supported = safe and supported_image(target)
                                caption = ""
                                if picture_table:
                                    ancestor = parents.get(node)
                                    while ancestor is not None and ancestor.tag != W + "tc":
                                        ancestor = parents.get(ancestor)
                                    if ancestor is not None:
                                        caption = _text(ancestor)
                                role = "header_artwork" if part.startswith("word/header") else ""
                                if section in ("", "cover") or part.startswith(("word/header", "word/footer")):
                                    # A descriptor belongs to its drawing, not every picture
                                    # sharing the paragraph. Only a single-picture paragraph
                                    # can also use the paragraph's caption as identity proof.
                                    labels = ([caption_text] if node not in frame_image_nodes
                                              and len(outside_images) == 1 else [])
                                    drawing = node
                                    while drawing in parents:
                                        if drawing.tag.rsplit("}", 1)[-1] in ("inline", "anchor", "shape"):
                                            break
                                        drawing = parents[drawing]
                                    if drawing is element and len(image_nodes) != 1:
                                        drawing = node
                                    for descriptor in drawing.iter():
                                        if descriptor.tag.rsplit("}", 1)[-1] in ("docPr", "cNvPr", "imagedata"):
                                            labels.extend(descriptor.get(attr, "") for attr in ("descr", "title"))
                                    label_roles = {_logo_label_role(label) for label in labels} - {""}
                                    concrete = label_roles.intersection(("brand_logo", "client_logo"))
                                    if label_roles:
                                        role = next(iter(concrete)) if len(concrete) == 1 else "logo"
                                # Previously repeated targets in one paragraph were
                                # collapsed. Expose each occurrence without renumbering
                                # later items referenced by already-saved source mappings.
                                prior_id, occurrence = image_occurrences.get(target, ("", 0))
                                item_id = f"{prior_id}-occurrence-{occurrence + 1}" if target and prior_id else None
                                added_id = add("image" if supported else "unsupported", part, position, text=caption,
                                    item_id=item_id,
                                    image_part=target if safe else "", relationship_id=rid,
                                    suggested_slot=_suggest("image", text, section, heading=bool(detected), part=part) if supported else "",
                                    note="" if supported else "External, missing or unsupported image. Export this drawing as PNG/JPEG and replace it after review.",
                                    image_role=role if supported else "",
                                    **(metadata(target) if supported else {}))
                                if supported and node in frame_image_nodes:
                                    native_frame_image_ids.add(added_id)
                                if supported and node in frame_client_pictures:
                                    frame_client_logo_ids.add(added_id)
                                if target:
                                    image_occurrences[target] = (prior_id or added_id, occurrence + 1)
                            graphics = [e for e in element.iter() if e.tag == A + "graphicData" and not e.get("uri", "").endswith("/picture")]
                            chart_ids, chart_labels, chart_notices = (), (), ()
                            if graphics:
                                from app.monthly_report_docx_chart_coverage import chart_relationship_evidence
                                chart_ids, chart_labels, chart_notices = chart_relationship_evidence(
                                    archive, graphics, relations, names)
                            legacy_groups = element.findall(".//" + V + "group")
                            legacy_shapes = [node for node in element.iter()
                                if node.tag in (V + "shape", V + "rect", V + "roundrect", V + "oval", V + "line")
                                and node.find(".//" + V + "imagedata") is None]
                            legacy_text = any(node.find(".//" + W + "txbxContent") is not None
                                              for node in legacy_shapes)
                            # A standalone Word text-frame blocker already owns its
                            # text-bearing VML wrapper. Inventory any sibling unlabeled
                            # shape separately, without double-counting that textbox.
                            remaining_legacy_shapes = [
                                node for node in legacy_shapes
                                if not (standalone_frame
                                        and node.find(".//" + W + "txbxContent") is not None)
                            ]
                            if graphics or legacy_groups or remaining_legacy_shapes:
                                from app.monthly_report_smartart import closed_smartart_text
                                smartart = closed_smartart_text(archive, graphics, relations) if section == "organization" and not legacy_groups and not legacy_text else None
                                if smartart is not None:
                                    add("text", part, position, text=smartart, suggested_slot="org_chart",
                                        note="Validated native SmartArt text")
                                else:
                                    diagram = any(e.get("uri", "").endswith("/diagram") for e in graphics)
                                    from app.monthly_report_native_design import native_layout_role
                                    native_role = native_layout_role(element, text, part=part, section=section,
                                                                     word_section=word_section) if not legacy_groups and not legacy_text else ""
                                    from app.monthly_report_native_design import mint_divider_background
                                    divergent_native = not alternatives_equivalent and (native_role or mint_divider_background(element, text))
                                    if divergent_native:
                                        alternate_positions.add((part, position))
                                        native_role = ""
                                    note = native_role or ("Alternate Word representations contain different or unsupported content. Review and replace this exact drawing; every original representation is retained." if divergent_native else
                                              "Unmapped native SmartArt: complete local text-only drawing could not be established." if diagram else
                                              "Unlabelled VML artwork: source shape is retained for layout review, not treated as empty text." if legacy_shapes and not drawing_labels and not text else
                                              "Native divider artwork" if detected and detected != "unmatched" else
                                              "Native Word drawing: preserve and review its complete page layout, or add a replacement picture. Nothing is executed during inspection.")
                                    # Recognized divider artwork is matched by exact note
                                    # elsewhere; it is not an unreadable cover object.
                                    if (not native_role and note != "Native divider artwork"
                                            and part == "word/document.xml" and word_section <= 2
                                            and section in ("", "cover")):
                                        note += " " + _cover_unreadable_object_note(
                                            element, word_section=word_section, position=position)
                                        if divergent_native:
                                            note += " The modern and fallback Word representations disagree."
                                    if chart_notices:
                                        note += " " + " ".join(chart_notices)
                                    add("native_layout" if native_role else "unsupported", part, position,
                                        text="\n".join(t for t in (text, drawing_text, *chart_labels) if t),
                                        relationship_id=";".join(chart_ids), note=note,
                                        drawing_labels=drawing_labels)
                            if element.find(".//" + W + "altChunk") is not None or element.tag == W + "altChunk":
                                add("unsupported", part, position, note="Embedded document content was not executed. Review it in the original.")
                            if element.find(".//" + W + "object") is not None or element.tag == W + "object":
                                add("unsupported", part, position, text=drawing_text,
                                    note="Embedded or unsupported Word object was not interpreted or executed. "
                                         "Review the exact source region in the original; supply an explicit safe replacement.",
                                    drawing_labels=drawing_labels)
                            if part == "word/document.xml":
                                if cover_open and not page_break:
                                    for item in items[first_item:]:
                                        if item.kind != "text" or item.section not in ("", "cover"):
                                            continue
                                        for line in item.text.splitlines():
                                            if 3 < len(line) < 180 and line not in cover_titles:
                                                cover_titles.append(line)
                                                if len(cover_titles) >= 12:
                                                    break
                                if (page_break or section not in ("", "cover")
                                        or element.find(".//" + W + "sectPr") is not None):
                                    cover_open = False
                                if element.find(".//" + W + "sectPr") is not None:
                                    word_section += 1
                            element.clear()
                            parent.remove(element)
                        stack.pop()
            referenced = {i.image_part for i in items if i.image_part}
            for name in sorted(names):
                if (name.startswith("word/media/") and name not in referenced
                        and name not in revision_removed_images and name not in attachment_preview_parts):
                    add("image" if supported_image(name) else "unsupported", name, 0, image_part=name,
                        note="Unplaced package asset; confirm whether it belongs in this report.")
            if risky:
                for name in sorted(risky):
                    add("unsupported", name, 0, note="Embedded object or macro; not opened or executed.")
    except (BadZipFile, KeyError, DefusedXmlException, ET.ParseError, etree.XMLSyntaxError, OSError, RuntimeError) as exc:
        raise ImportError("This DOCX could not be safely read. No library content was changed.") from exc
    # Full-page native divider art can precede its title (and many empty anchor
    # paragraphs). Associate it with the next heading in that same Word section.
    for position, word_number in background_positions:
        if any(item.part == "word/document.xml" and item.position == position
               and item.kind == "unsupported"
               and item.note.startswith(("External,", "Embedded", "Unmapped native")) for item in items):
            continue  # A broken/external picture never becomes approved page furniture.
        heading = next((item for item in items if item.part == "word/document.xml"
                        and item.word_section == word_number and item.position >= position
                        and item.kind == "text" and (item.note == "Native section heading"
                            or _heading(item.text) not in (None, "unmatched"))), None)
        if heading is None:
            continue
        between = [item for item in items if item.part == "word/document.xml"
                   and position < item.position < heading.position]
        if any(part == "word/document.xml" and position <= blocked <= heading.position
               for part, blocked in alternate_positions):
            continue  # Heading recovery cannot erase an alternate-content safety finding.
        if any(item.kind == "table" or (item.kind == "text"
               and item.note != "Native section heading"
               and not re.fullmatch(r"(?:\d{1,3}[.)]?\s*)*", heading_fragment(item.text)))
               or ((position, word_number) in mint_background_positions and item.kind == "unsupported"
                   and item.note not in ("Native divider artwork", "Native section heading"))
               for item in between):
            continue  # A real narrative/table interrupts the decorative canvas.
        target = heading.section if heading.note == "Native section heading" else _heading(heading.text)
        for index, item in enumerate(items):
            if item.part == "word/document.xml" and position <= item.position <= heading.position:
                slot = "divider_" + target if item.kind == "image" else ""
                items[index] = replace(item, section=target, suggested_slot=slot,
                                       note=item.note if item.note == "Native section heading" else "Native divider artwork")
    items = _classify_logo_items(items, native_frame_text=native_frame_text,
                                 native_frame_image_ids=native_frame_image_ids)
    # Apply frame evidence AFTER global caption/exact-byte classification. This
    # hint belongs only to the source SHA + occurrence ID; it must never seed
    # digest-role propagation to a sibling, header, or unlabelled contents image.
    items = [replace(item, image_role="client_logo" if item.image_role in ("", "logo", "client_logo") else "logo",
                     suggested_slot="client_logo" if item.image_role in ("", "logo", "client_logo") else "")
             if item.kind == "image" and item.id in frame_client_logo_ids else item for item in items]
    workflow_captions = workflow_picture_captions(items)
    items = [replace(item, suggested_slot=workflow_captions[item.id][0])
             if item.id in workflow_captions else item for item in items]
    version = 0
    if revision_changes:
        from app.monthly_report_revision_view import VERSION
        version = VERSION
        # Old ordinal IDs must not silently bind to a different item after
        # removal of move-from content or deleted rows. Original hashes stay true.
        items = [replace(item, id=f"current-v{version}-" + item.id) for item in items]
        notices.append("Tracked changes use their final accepted view. Deleted and moved-from text is excluded; the uploaded original is unchanged.")
    if comment_changes:
        notices.append("Word comments are excluded from report previews and downloads; the uploaded original is unchanged.")
    identified_period, period_notices = report_period_from_title_candidates(tuple(cover_titles[:12]))
    if identified_period is not None:
        notices.append("Source report title indicates " + identified_period.label +
                       ". Confirm the reporting month when saving; unrelated cover or print dates do not decide it.")
    notices.extend(period_notices)
    return DocxInspection(digest.hexdigest(), tuple(items), tuple(titles[:12]), tuple(notices),
                          word_section, version, tuple(cover_titles[:12]))


def inspect_docx_recovering(path: Path) -> DocxInspection:
    """Inspect, reclaiming retained heap once if the container is out of memory.

    A large supported report can fail inspection purely because earlier work
    retained heap (PDF store, glibc arenas) in a capped container. That is a
    capacity event, not a bad file: reclaim and retry once before giving up.
    """
    try:
        return inspect_docx(path)
    except (MemoryError, OSError) as first:
        return _inspect_after_reclaim(path, first)
    except ImportError as first:
        # A mid-read zip failure under memory/IO pressure surfaces as this
        # wrapped rejection; a genuinely corrupt file fails identically on
        # the retry, so one reclaim-and-retry is safe either way.
        if str(first) != "This DOCX could not be safely read. No library content was changed.":
            raise
        return _inspect_after_reclaim(path, first)


def _inspect_after_reclaim(path: Path, first: BaseException) -> DocxInspection:
    import gc
    gc.collect()
    try:
        from app.monthly_report_render_jobs import _reclaim_preview_heap, release_pdf_store
        release_pdf_store()
        _reclaim_preview_heap()
    except Exception:
        pass
    try:
        return inspect_docx(path)
    except BaseException as retry_failure:
        raise retry_failure from first


def read_import_image(path: Path, item: ImportItem, *, line_art: bool = True, preview: bool = False,
                      preserve_transparency: bool | None = None, source_view=None):
    """Public byte-read boundary: independently verify every explicit view."""
    options = dict(line_art=line_art, preview=preview, preserve_transparency=preserve_transparency)
    if source_view is not None:
        from app.monthly_report_operational_source import verified_operation
        with verified_operation(path, source_view) as operation:
            return _read_import_image(path, item, **options, source_view=operation.view, _operation=operation)
    return _read_import_image(path, item, **options)


def _read_import_image(path, item, *, line_art=True, preview=False, preserve_transparency=None,
                       source_view=None, _operation=None):
    if source_view is not None:
        from app.monthly_report_operational_source import checked_operation, lookup_original
        operation = checked_operation(path, source_view, _operation)
        binding, rendered = lookup_original(source_view, item.id)
        original = next((i for i in source_view.original_inspection.items if i.id == item.id), None)
        if rendered is None or original != item:
            raise ImportError("The image occurrence does not match the verified original audit.")
        return read_import_image(operation.rendition_path, rendered, line_art=line_art, preview=preview,
                                 preserve_transparency=preserve_transparency)
    if item.kind != "image" or not item.image_part.startswith("word/media/"):
        raise ImportError("Select an extractable image.")
    try:
        with _package(path) as archive:
            info = archive.getinfo(item.image_part)
            if info.file_size > 30 * 1024 * 1024:
                raise ImportError("This image exceeds 30 MB. Export a smaller copy from Word.")
            raw = archive.read(item.image_part)
    except (BadZipFile, KeyError, OSError, RuntimeError) as exc:
        raise ImportError("This report picture could not be read. Upload the original DOCX again and choose Analyze report. Saved versions were not changed.") from exc
    suffix = Path(item.image_part).suffix.lower()
    if suffix in {".emf", ".wmf"}:
        from app.monthly_report_metafiles import rasterize_metafile
        raw, suffix = rasterize_metafile(raw, suffix), ".png"
    if preserve_transparency is None:
        preserve_transparency = item.suggested_slot in ("brand_logo", "client_logo")
    return normalize_report_image(raw, suffix, line_art=line_art, preserve_transparency=preserve_transparency,
                                  frame=(4, 5) if preview else (7, 9), dpi=96 if preview else 200)


def map_items(path: Path, inspection: DocxInspection, mappings: tuple[ImportMapping, ...], *, source_view=None) -> MappedImport:
    """Build selected mappings after independent source-view verification."""
    if source_view is not None:
        from app.monthly_report_operational_source import verified_operation
        with verified_operation(path, source_view, inspection) as operation:
            return _map_items(path, inspection, mappings, source_view=operation.view, _operation=operation)
    return _map_items(path, inspection, mappings)


def _map_items(path, inspection, mappings, *, source_view=None, _operation=None):
    known = {b.key: b for s in known_sections() for b in s.blocks} | {b.key: b for b in layout_blocks()}
    from app.monthly_report_operational_source import checked_operation, operational_items
    if source_view is not None:
        checked_operation(path, source_view, _operation)
    items = {i.id: i for i in operational_items(inspection, source_view)}
    grouped, overrides, assets, mapped = {}, {}, {}, []
    total = 0
    for mapping in mappings:
        if mapping.item_id not in items or mapping.slot not in known or mapping.item_id in mapped:
            raise ImportError("Each selected item needs one valid destination.")
        item, spec = items[mapping.item_id], known[mapping.slot]
        if item.kind == "source_attachment":
            raise ImportError("Attached originals must go through source-file review, not direct report mapping.")
        if item.kind == "unsupported":
            raise ImportError("Unsupported items must remain in review until replaced with supported content.")
        block = grouped.get(mapping.slot, ResolvedBlock(mapping.slot, "Library"))
        reference = f"docx:{inspection.sha256}:{item.id}"
        if item.kind == "image":
            if mapping.slot == "cover_photo" and is_header_artwork(item):
                raise ImportError("Header artwork has no confirmed photograph role. Keep it out of the cover photo and confirm its identity first.")
            if mapping.slot == "cover_photo" and is_logo_artwork(item):
                raise ImportError("This image is identified as a logo. Keep it in a branding slot and choose a photograph for the cover.")
            if spec.type not in ("image_page", "image_grid", "pdf_pages"):
                raise ImportError("An image needs an image destination.")
            if spec.type == "image_page" and block.asset_hashes:
                raise ImportError("Choose one image for each single-image destination.")
            normalized = _read_import_image(path, item,
                line_art=mapping.slot not in ("cover_photo", "improvements") and not mapping.slot.startswith("divider_"),
                preserve_transparency=mapping.slot in ("brand_logo", "client_logo"), source_view=source_view, _operation=_operation)
            digest = hashlib.sha256(normalized.data).hexdigest() + "." + normalized.extension
            if digest not in assets:
                total += len(normalized.data)
                if total > MAX_NORMALIZED_BYTES:
                    raise ImportError("Selected normalized images exceed 60 MB. Import fewer assets at a time.")
                assets[digest] = normalized.data
            contexts = dict(block.asset_provenance)
            contexts[digest] = tuple(dict.fromkeys((*contexts.get(digest, ()), reference)))
            block = replace(block, asset_hashes=block.asset_hashes + (digest,), asset_provenance=tuple(contexts.items()),
                            asset_captions=block.asset_captions + (item.text,))
        elif item.kind == "table":
            if spec.type not in ("table", "work_order_grid") and mapping.slot != "contact_matrix":
                raise ImportError("A table needs a table destination.")
            if block.rows:
                raise ImportError("Map one table per destination; review additional tables separately.")
            width = len(item.rows[0])
            indices = mapping.columns or tuple(range(width))
            if len(set(indices)) != len(indices) or any(i < 0 or i >= width for i in indices):
                raise ImportError("Invalid imported table column mapping.")
            header_row = item.table_header_row if mapping.first_row_header else 0
            labels = item.rows[header_row] if mapping.first_row_header else tuple(f"Column {i+1}" for i in range(width))
            from app.monthly_report_word_table_bands import typed_data_rows
            rows = typed_data_rows(item, header_row + 1 if mapping.first_row_header else 0)
            # Reconstruct only a fully recognized, geometry-proved vendor list.
            # Explicit user column selections remain authoritative.
            if mapping.slot == "subcontractor_matrix" and mapping.first_row_header and not mapping.columns:
                from app.monthly_report_vendor_groups import grouped_vendor_contacts
                grouped_vendor = grouped_vendor_contacts(item)
                if grouped_vendor is not None:
                    labels, rows = grouped_vendor.columns, grouped_vendor.rows
                    indices = tuple(range(len(labels)))
            specs = tuple(ColumnSpec(f"imported_{j}", labels[i].strip() or f"Column {i+1}") for j, i in enumerate(indices))
            # Duplicate merged headers would overwrite values in the editor's dict.
            labels_seen = set()
            columns = []
            for j, col in enumerate(specs):
                title = col.title
                if title in labels_seen:
                    title += f" ({j+1})"
                labels_seen.add(title)
                columns.append(replace(col, title=title))
            overrides[mapping.slot] = replace(spec, type="table", columns=tuple(columns))
            block = replace(block, rows=tuple(tuple(row[i] for i in indices) for row in rows))
            if header_row:
                block = replace(block, text="\n\n".join(t for t in (block.text, item.rows[0][0]) if t))
        else:
            if spec.type not in ("rich_text", "stock_text") and not (mapping.slot == "org_chart" and item.note == "Validated native SmartArt text"):
                raise ImportError("Text needs a narrative or footer destination.")
            block = replace(block, text="\n\n".join(t for t in (block.text, item.text) if t))
        grouped[mapping.slot] = replace(block, references=block.references + (reference,))
        mapped.append(item.id)
    if not grouped:
        raise ImportError("Select at least one item and confirm its destination.")
    return MappedImport(tuple(grouped.values()), tuple(overrides.values()), tuple(assets.items()), tuple(mapped))


def imported_draft(profile: ReportProfile, period: ReportPeriod, prepared_by: str, mapped: MappedImport) -> ReportDraft:
    overrides = {b.key: b for b in (*profile.block_overrides, *mapped.overrides)}
    keys = {b.key for b in mapped.blocks}
    sections = tuple(replace(s, included=any(b.key in keys for b in s.blocks),
                             blocks=tuple(overrides.get(b.key, b) for b in s.blocks)) for s in profile_sections(profile))
    footer = next((b.text for b in mapped.blocks if b.key == "footer_text"), "")
    blocks = []
    from app.monthly_report_asset_review import preserve_asset_reviews
    for block in mapped.blocks:
        reviewed = block.client_reviewed_fingerprint == block.fingerprint
        block = preserve_asset_reviews(block, replace(
            block, source="Omit" if block.key == "cover_photo" and block.source == "Omit" else "Last month"))
        blocks.append(replace(block, client_reviewed_fingerprint=block.fingerprint if reviewed else ""))
    return ReportDraft(profile, period, prepared_by, sections, tuple(blocks), footer)
