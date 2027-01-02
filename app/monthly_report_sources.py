"""Local monthly evidence ingestion, cached by digest on the runtime disk.

No model calls run here. Decode, validate, prepare thumbnails and normalize
images on the caller thread; only prepared network requests enter receipt_jobs.
"""

from __future__ import annotations

from collections import OrderedDict
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from io import BytesIO, StringIO
from contextlib import closing, contextmanager
from itertools import groupby
import codecs
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
from xml.etree.ElementTree import ParseError as XMLParseError
from zipfile import BadZipFile
import zlib
from time import perf_counter

import pymupdf as fitz
from lxml.etree import XMLSyntaxError
from openpyxl import load_workbook

from app import monthly_report_library as library, monthly_report_import as docx_import, ocr
from app import monthly_report_pdf_reader as pdf_reader
from app import monthly_source_parse_manifest as parse_manifest
from app.content_cache import ContentDigests
from app.extracted_text import normalize_extracted_text
from app.monthly_latency_spans import measure_span, record_span
from app.monthly_report_docx import ReportImage, normalize_report_image
from app.monthly_report_print_pages import PRINT_CACHE_PURPOSE, PRINT_PAGE_DPI, print_page_image
from app.monthly_report_import import inspect_docx, read_import_image
from app.monthly_report_model import ReportPeriod, ReportProfile, ReportSource, ResolvedBlock
from app.monthly_report_size_limits import limit_bytes
from app.monthly_report_upload_limits import byte_limit_label, source_size_error
from app.monthly_report_streamed_upload import StagedUpload
from app.monthly_report_latency_trace import mark, span, traced


CLASSIFICATIONS = (
    "Vendor service", "Water treatment", "Improvement / training photo", "CMMS export",
    "MBCx", "Utility results", "Proposal / quote", "Capital renewal", "Training", "Reference only",
)
MAX_FILE_BYTES = limit_bytes("MSAPO_MAX_SOURCE_FILE_MB", 100)
MAX_REPORT_BYTES = limit_bytes("MSAPO_MAX_SOURCE_REPORT_MB", 400)
MAX_SOURCES = 50
MAX_REPORT_TEXT = 800_000
MAX_PAGES = 500
MAX_EMBED_PAGES = 150
from app.monthly_report_size_limits import MAX_PREPARED_IMAGES_BYTES, MAX_PREPARED_IMAGES_MB
MAX_CACHED_PAGE_IMAGE_BYTES = MAX_PREPARED_IMAGES_BYTES  # A single included page cannot exceed this report budget.
MAX_VISION_PAGES = ocr._MAX_PDF_PAGES
MAX_TABLE_CELLS = 200_000
MAX_TABLE_ROWS = 20_000
MAX_WORKBOOK_PARTS = 2000
MAX_WORKBOOK_BYTES = 80 * 1024 * 1024
MAX_WORKBOOK_PART_BYTES = 32 * 1024 * 1024
MAX_WORKSHEETS = 30
SUPPORTED = ocr.SUPPORTED_IMAGE_SUFFIXES | {".pdf", ".docx", ".xlsx", ".csv", ".eml", ".msg", ".txt"}
PAGE_DESTINATIONS = ("vendor_reports", "water_reports", "mbcx_report", "utility_analysis", "improvements",
                     "accounts_receivable_pdf", "training_summary", "end_of_life")


@dataclass(frozen=True)
class SourceTable:
    name: str
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    # XLSX review provenance; CSV and legacy cache tables use safe defaults.
    hidden: bool = False
    missing_formula_cache_count: int = 0
    missing_formula_cache_cells: tuple[str, ...] = ()
    # Original XLSX worksheet coordinates. Empty defaults keep older caches
    # readable without inventing physical row numbers from parsed indexes.
    worksheet_header_row: int = 0
    worksheet_row_numbers: tuple[int, ...] = ()


@dataclass(frozen=True)
class DocxTableInventory:
    """Original Word table and row coordinates, without duplicating cell text."""
    item_number: int
    item_id: str
    part: str
    position: int
    word_section: int
    row_digests: tuple[str, ...]
    row_roles: tuple[str, ...]


@dataclass(frozen=True)
class SourceContent:
    source: ReportSource
    tables: tuple[SourceTable, ...] = ()
    # DOCX raster images correspond to item indices, not invented page numbers.
    image_items: tuple[tuple[int, str], ...] = ()
    # Disposable OCR evidence: (page, start, end, confidence, unrotated-page bbox).
    # This is retained in the source extraction cache, not human report edits.
    ocr_spans: tuple[tuple[int, int, int, float, tuple[float, float, float, float]], ...] = ()
    # Word item numbers are extraction coordinates, not physical page numbers.
    docx_tables: tuple[DocxTableInventory, ...] = ()


def worksheet_row_locations(table: SourceTable) -> tuple[str, ...]:
    """Return exact XLSX cell ranges, or no locations for an old/invalid cache."""
    from openpyxl.utils import get_column_letter
    header, rows = table.worksheet_header_row, table.worksheet_row_numbers
    if (type(header) is not int or not 1 <= header <= MAX_TABLE_ROWS
            or not isinstance(rows, tuple) or not isinstance(table.name, str)
            or len(rows) != len(table.rows) or not table.columns or len(table.columns) > 200
            or any(type(n) is not int or not 1 <= n <= MAX_TABLE_ROWS for n in rows)
            or any(a >= b for a, b in zip((header, *rows), rows))):
        return ()
    sheet = table.name.replace("'", "''")
    last = get_column_letter(len(table.columns))
    return tuple(f"'{sheet}'!A{number}:{last}{number}" for number in rows)


def _path(profile: ReportProfile, digest: str, suffix: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or suffix not in SUPPORTED | {".json"}:
        raise ValueError("Invalid monthly source reference.")
    return library._profile_path(profile.contract, profile.key) / "sources" / (digest + suffix)


def file_size_limit(suffix: str) -> int:
    """One file-type admission rule for upload, stored reads, and UI guidance."""
    return docx_import.MAX_DOCX_BYTES if suffix.casefold() == ".docx" else MAX_FILE_BYTES


def _original_candidates(profile: ReportProfile, digest: str, suffix: str) -> tuple[Path, ...]:
    """Locations an immutable original may durably occupy, in trust order.

    Manual source uploads and restorations write ``sources/``; an accepted
    report import retains its verified original under ``imports/`` and in the
    shared object pool. Readers verify size and digest at open regardless of
    which location serves the bytes.
    """
    primary = _path(profile, digest, suffix)
    candidates = [primary]
    imported = library._profile_path(profile.contract, profile.key) / "imports" / (digest + suffix)
    if imported != primary:
        candidates.append(imported)
    from app.monthly_report_objects import object_path
    pooled = object_path(primary)
    if pooled is not None:
        candidates.append(pooled)
    return tuple(candidates)


def _pool_recovery_ok(profile: ReportProfile, digest: str) -> bool:
    """True when this profile keeps a durable local trace of the digest.

    The shared object pool is content-addressed across profiles, so an
    ungated pool read would let one profile open another's original by hash
    alone. Only a profile whose own tree names the digest (an import
    retention, a prepared derivative, saved metadata) may recover bytes from
    the pool; a foreign profile sees a missing original.
    """
    base = library._profile_path(profile.contract, profile.key)
    if not base.is_dir():
        return False
    needle = "*" + digest.casefold() + "*"
    return next(base.rglob(needle), None) is not None


def _existing_original_path(profile: ReportProfile, digest: str, suffix: str) -> Path:
    """The first durable location holding this original, or the canonical one."""
    candidates = _original_candidates(profile, digest, suffix)
    for candidate in candidates:
        # Presence only: is_file() would require st_mode from stat, but a
        # racing read only guarantees a size; every candidate is a file path
        # by construction.
        if candidate.exists():
            if candidate == candidates[-1] and len(candidates) > 1 and not _pool_recovery_ok(profile, digest):
                # The pooled copy is a same-profile backup only; without a
                # local trace of the digest this profile never owned it.
                continue
            return candidate
    return candidates[0]


def source_bytes(profile: ReportProfile, source: ReportSource, *, _digests: ContentDigests | None = None) -> bytes:
    path = _existing_original_path(profile, source.sha256, source.suffix)
    limit = file_size_limit(source.suffix)
    if path.stat().st_size > limit:
        raise ValueError("Saved source exceeds the file limit. " + source_size_error(source.suffix, limit))
    # The original may change between stat and open. Bound the actual read
    # before hashing; never accept a truncated prefix as the saved original.
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Saved source exceeds the file limit. " + source_size_error(source.suffix, limit))
    checked_digest = _digests.digest(raw).hex() if _digests is not None else hashlib.sha256(raw).hexdigest()
    if checked_digest != source.sha256:
        raise ValueError("A source file failed its integrity check.")
    return raw


def _stream_verified_original(profile: ReportProfile, source: ReportSource) -> None:
    """source_bytes' checks and messages, reading the original in 1 MiB chunks.

    For a check whose bytes are not needed: reading the whole original to hash
    it held a 100 MiB DOCX in memory at once (128 MiB peak, Codex on #955).
    """
    path = _existing_original_path(profile, source.sha256, source.suffix)
    limit = file_size_limit(source.suffix)
    if path.stat().st_size > limit:
        raise ValueError("Saved source exceeds the file limit. " + source_size_error(source.suffix, limit))
    digest, total = hashlib.sha256(), 0
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            total += len(chunk)
            # The original may grow between stat and read: bound what is read.
            if total > limit:
                raise ValueError("Saved source exceeds the file limit. " + source_size_error(source.suffix, limit))
            digest.update(chunk)
    if digest.hexdigest() != source.sha256:
        raise ValueError("A source file failed its integrity check.")


def _date(value: str) -> str:
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y",
                "%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y",
                "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(value.strip(), fmt).date().isoformat()
        except ValueError:
            pass
    return ""


_MONTH_WORD = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|"
               r"Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|"
               r"Nov(?:ember)?|Dec(?:ember)?)")
_HEADER_DATE = re.compile(
    r"\b(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/(?:\d{4}|\d{2})|"
    + _MONTH_WORD + r" \d{1,2},? \d{4}|\d{1,2} " + _MONTH_WORD + r" \d{4})\b",
    re.I)


def _labeled_service_date(text):
    """Use explicit native date labels, never a filename or an invented day.

    A service/inspection date is stronger than the document issue date.
    Multiple distinct or invalid values in the chosen label class stay
    unresolved rather than silently choosing a possibly historical day.
    """
    # Bare label lines are trusted only when every bare date field on the
    # page holds a readable date; "Completion Date / Invalid date" means the
    # form's dates are in doubt and stay unresolved.
    bare = re.findall(r"(?im)^[ \t]*[a-z][a-z &/]{0,30}\bdate[ \t]*\r?\n[ \t]*([^\r\n]{1,160})", text)
    bare_ok = all(len(_HEADER_DATE.findall(" ".join(value.split()))) == 1 for value in bare)
    for labels in ("service date|completed date|inspection date|visit date|date collected|collection date",
                   "report date|date"):
        values = re.findall(
            r"(?im)^[ \t]*(?:" + labels + r")[ \t]*[:=][ \t]*([^\r\n]{1,160})", text)
        # Form PDFs often print a field's label on its own line and the value
        # on the next one. Only a line that is the bare label counts.
        values += [value for value in re.findall(
            r"(?im)^[ \t]*(?:" + labels + r")[ \t]*\r?\n[ \t]*([^\r\n]{1,160})", text)
            if bare_ok and len(_HEADER_DATE.findall(" ".join(value.split()))) == 1]
        if not values:
            continue
        dates = []
        for value in values:
            matches = _HEADER_DATE.findall(" ".join(value.split()))
            if len(matches) != 1 or not (observed := _date(matches[0])):
                return ""
            dates.append(observed)
        return dates[0] if len(set(dates)) == 1 else ""
    return ""


def native_action_lines(source: ReportSource, *, passage_pages=None):
    """Price-free native work lines with their actual selected page origins."""
    from app.monthly_report_content_policy import contains_price, source_page_status
    from app.monthly_report_vendor_passages import read_vendor_document
    if passage_pages is None:
        passage_pages = read_vendor_document(source)
    found = {}
    for number in source.selected_pages:
        if not 1 <= number <= len(source.page_texts):
            continue
        text = source.page_texts[number - 1]
        if source_page_status(source, number)[0] != "technical":
            continue
        if number in passage_pages:
            # Validated native PDF action spans are already complete, exact
            # source occurrences. Do not join unrelated labeled blocks.
            lines = tuple(p.text for p in passage_pages[number][0]
                          if p.field == "actions")
        else:
            # An unlabelled PDF often wraps "Inspected ... confirmed it" and
            # "did not start" into separate physical text lines. The Activity
            # editor already uses this conservative qualifier-aware grouping.
            # Reuse it *per page* before claiming completed-action evidence;
            # a truncated first line must not acquire a false positive cite.
            from app.monthly_report_structured_uploads import _logical_activity_lines
            lines = _logical_activity_lines(text.splitlines())
        for line in lines:
            line = line.strip()
            uncertain_work = re.search(
                r"\b(?:not|never|cannot|unable|recommend\w*|propos\w*|planned?|planning|"
                r"scheduled?|pending|awaiting|will|would|should|could|must|needs?|required|"
                r"if|unless|to be)\b|\b\w+n['’]t\b", line, re.I)
            if (re.search(r"\b(completed|repaired|replaced|inspected)\b", line, re.I)
                    and not uncertain_work and not contains_price(line)):
                found.setdefault(line, []).append(number)
    return tuple((line, tuple(dict.fromkeys(pages))) for line, pages in found.items())


def action_evidence(source: ReportSource):
    """Separate supported native action wording from edits needing source review.

    Never rewrite human fields. Unmatched wording may be a valid human summary,
    but must not acquire invented page citations merely because pages are selected.
    """
    supported = dict(native_action_lines(source))
    accepted, needs_review = [], []
    for line in dict.fromkeys(line.strip() for line in source.actions.splitlines() if line.strip()):
        if line in supported:
            accepted.append((line, supported[line]))
        else:
            needs_review.append(line)
    return tuple(accepted), tuple(needs_review)


def _native_site_evidence(source, profile, *, tables=()):
    """Return primary identity, empty for conflict, None for no evidence.

    Do not choose a site if the file's own names conflict, even on a one-site report.
    """
    evidence = _native_sites(source, profile, tables)
    if evidence is None:
        return None
    if len(evidence) != 1 or next(iter(evidence))[0] == "ambiguous":
        return ""
    return next(iter(evidence.values()))


def named_report_sites(source, profile, *, tables=()):
    """Keys of the report's sites that the file's own labels name; none when they name any other place."""
    evidence = _native_sites(source, profile, tables) or {}
    if any(kind != "site" for kind, _ in evidence):
        return ()
    return tuple(site.key for site in profile.facilities if ("site", site.key) in evidence)


def _native_sites(source, profile, tables):
    """{(kind, identity): name as written}; None without evidence, empty when a row has no site.

    A site's name in comparison prose or in a filename never sets scope.
    Native labels and a bounded, standalone document masthead can.
    """
    from itertools import islice
    from app.monthly_report_vendor_passages import passage_notice

    def norm(value):
        return " ".join(value.casefold().replace("’", "'").split())

    names = {}
    titles = {}
    for site in profile.facilities:
        for name in (site.key, site.title, *site.aliases):
            names.setdefault(norm(name), set()).add(site.key)
        titles[norm(site.title)] = site.title
    contract = norm(profile.contract)
    evidence = {}

    def record(value, *, canonical=False):
        key = norm(value)
        matches = names.get(key, ())
        if len(matches) == 1:
            identity = ("site", next(iter(matches)))
        elif not matches:
            identity = ("external", key)
        else:
            identity = ("ambiguous", key)
        if canonical and len(matches) == 1:
            value = next(site.title for site in profile.facilities if site.key == identity[1])
        evidence.setdefault(identity, value.strip())

    if source.suffix in (".csv", ".xlsx"):
        if not tables:
            return None
        for table in tables:
            indexes = [i for i, title in enumerate(table.columns) if norm(title) in
                       {"facility", "site", "building", "campus", "service site", "service location"}]
            if len(indexes) != 1 or table.hidden:
                return None
            col, = indexes
            for row in table.rows:
                if col >= len(row) or not row[col].strip():
                    return {}
                record(row[col])

    for number, text in enumerate(source.page_texts, 1):
        if source.suffix in (".csv", ".xlsx"):
            break
        if source.suffix == ".pdf" and (number in source.needs_vision
                or passage_notice(number, reason="geometry") in source.notices):
            continue
        for match in re.finditer(
            r"(?im)^[ \t]*(?:facility|site|building|service (?:site|location))"
            r"[ \t]*[:=][ \t]*([^\r\n]{1,160})", text
        ):
            if match[1].strip():
                record(match[1].strip())
        # A bare label line with its value on the next line. Only a value that
        # names a known site counts here; an unknown name is not evidence of
        # another site, because a form's next line can be any field.
        for match in re.finditer(
            r"(?im)^[ \t]*(?:facility|site|building|location|service (?:site|location))"
            r"[ \t]*\r?\n[ \t]*([^\r\n]{1,160})", text
        ):
            if norm(match[1]) in names:
                record(match[1].strip(), canonical=True)
        # Physical mastheads occupy their own line, not prose around a name.
        # A contract-qualified heading also identifies an out-of-scope site
        # even when the active profile lacks that site's aliases entirely.
        lines = (line.strip() for line in text.splitlines() if line.strip())
        for line in islice(lines, 6):
            if len(line) > 160:
                continue
            header = norm(line)
            if header in titles:
                record(titles[header])
            elif header in names and (" " in header or line.isupper() and len(line) >= 3):
                record(line, canonical=True)
            qualified = re.fullmatch(r"([^/|]+?)\s*[/|]\s*([^/|]+)", line)
            if qualified and norm(qualified[1]) == contract:
                record(qualified[2], canonical=True)
    return evidence or None


_WATER_ANALYTES = tuple(re.compile(r"\b" + term + r"\b") for term in (
    "conductivity", "hardness", "alkalinity", "inhibitor", "cycles(?: of concentration)?",
    "(?:free |total )?chlorine", "bromine", "phosphate", "sulfite", "molybdate", "orp", "tds"))
_WATER_LAB = (re.compile(r"\blegionella\b"), re.compile(r"\b(?:cfu|colony)\b"),
              re.compile(r"\b(?:date collected|sample(?:d| id| location)?)\b"))


def _water_panel(sample: str) -> bool:
    """Three or more distinct water chemistry analytes, read case-folded."""
    return sum(1 for pattern in _WATER_ANALYTES if pattern.search(sample)) >= 3


def _water_lab_result(sample: str) -> bool:
    """A Legionella culture result with its sample record."""
    return all(pattern.search(sample) for pattern in _WATER_LAB)


def suggest_facts(source: ReportSource, profile: ReportProfile, *, tables=()) -> ReportSource:
    text = "\n".join(source.page_texts)
    from app.monthly_report_vendor_passages import passage_notice
    # Never infer date/site/vendor from page furniture next to unrelated
    # physical columns. The original page text remains available for review.
    uncertain_pdf_pages = {
        number for number in range(1, len(source.page_texts) + 1)
        if source.suffix == ".pdf"
        and passage_notice(number, reason="geometry") in source.notices
    }
    metadata_text = "\n".join(
        value for number, value in enumerate(source.page_texts, 1)
        if number not in uncertain_pdf_pages)
    sample = (source.filename + "\n" + text[:30_000]).casefold()
    # A bare "work order" in a document is not a CMMS export: the CMMS
    # structured editor only handles tabular exports, and a PDF that merely
    # mentions work orders is prose, not a data export. "cmms" and "task
    # code" still count for any file type.
    cmms_terms = ("cmms", "task code")
    if source.suffix in (".csv", ".xlsx"):
        cmms_terms += ("work order",)
    patterns = (("Water treatment", ("water treatment", "conductivity", "water analysis")),
                ("CMMS export", cmms_terms),
                ("MBCx", ("mbcx", "commissioning")),
                ("Utility results", ("utility results", "utility analysis", "utility consumption", "utility scorecard", "energy consumption")),
                ("Proposal / quote", ("proposal", "quotation", "quote")),
                ("Capital renewal", ("capital renewal", "end of useful life")),
                ("Training", ("training", "safety briefing")),
                ("Vendor service", ("service report", "service visit", "maintenance report")))
    hits = [kind for kind, terms in patterns if any(term in sample for term in terms)]
    # A document's own title decides its type. A vendor service report that
    # mentions a quote or a water reading in its body is still a service
    # report; the body words alone made it "Reference only", which left its
    # completed work unrouted. Conflicting titles keep the word count rule.
    from app.monthly_report_pre_model_routing import structured_service_job_summary, title_source_type
    titled, titles = title_source_type(text)
    if (not titled and not titles and not uncertain_pdf_pages
            and set(hits) <= {"Vendor service", "Proposal / quote"}
            and structured_service_job_summary(source.page_texts)):
        titled = "Vendor service"
    title_text = "\n".join(titles).casefold()
    # A title that itself names two types ("Utility analysis and maintenance
    # report") is still mixed and waits for a person to choose.
    if titled and [kind for kind, terms in patterns
                   if any(term in title_text for term in terms)] in ([], [titled]):
        hits = [titled]
    # An untitled water treatment service report reads as both a water report
    # and a service report. Several distinct water chemistry analytes decide
    # it: a pump or VFD service report may mention one reading, not a panel.
    # A lab result for Legionella names no other type at all.
    if not titled and set(hits) == {"Water treatment", "Vendor service"} and _water_panel(sample):
        hits = ["Water treatment"]
    elif not hits and _water_lab_result(sample):
        hits = ["Water treatment"]
    classification = hits[0] if len(hits) == 1 else "Reference only"
    if not hits and source.suffix in ocr.SUPPORTED_IMAGE_SUFFIXES:
        classification = "Improvement / training photo"
    def labeled(label):
        match = re.search(r"(?im)^[ \t]*(?:" + label + r")[ \t]*[:=][ \t]*([^\r\n]{1,160})", metadata_text)
        return match[1].strip() if match else ""
    service_date = _labeled_service_date(metadata_text)
    facility = _native_site_evidence(source, profile, tables=tables) or ""
    source = replace(source, classification=classification)
    from app.monthly_report_vendor_passages import read_vendor_document
    limit_pages = set()
    passage_pages = read_vendor_document(source, limit_pages=limit_pages)
    labeled_pages = tuple(passage_pages)
    pending = [n for n, (_, review) in passage_pages.items() if review]
    from app.monthly_report_vendor_passages import FIELD_PATTERNS
    patterns = FIELD_PATTERNS
    field_values, field_pages = {}, {}
    for field, term in patterns.items():
        values = []
        field_pages[field] = []
        for n, page_text in enumerate(source.page_texts, 1):
            if n in passage_pages:
                page_values = [p.text for p in passage_pages[n][0] if p.field == field]
            else:
                page_values = [line.strip() for line in page_text.splitlines() if re.search(term, line, re.I)]
            if page_values:
                values.extend(page_values)
                field_pages[field].append(n)
        field_values[field] = "\n".join(values)
    oversized = [field for field, value in field_values.items() if len(value) > 6000] if labeled_pages else []
    from app.monthly_report_vendor_passages import passage_notice
    oversized_pages = sorted(limit_pages | {n for field in oversized for n in field_pages[field]})
    notices = tuple(dict.fromkeys((*source.notices,
        *(passage_notice(n, reason="limit") for n in oversized_pages),
        *(passage_notice(n) for n in pending if n not in oversized_pages and n not in uncertain_pdf_pages))))
    def lines(term, field=""):
        if labeled_pages and field:
            return field_values[field] if field not in oversized else ""
        return "\n".join(line.strip() for line in text.splitlines() if re.search(term, line, re.I))[:6000]
    actions = "\n".join(line for line, _ in native_action_lines(source, passage_pages=passage_pages))
    actions = "" if labeled_pages and len(actions) > 6000 else actions[:6000]
    from app.monthly_report_source_details import body_dates, consistent_month, labeled_service_dates, title_page_month
    labeled_service, labeled_values, labels_clean = labeled_service_dates(metadata_text)
    if labeled_service:
        # An ambiguous service label cannot be replaced by a generic timestamp
        # or a title month. Several labeled rows that agree on one month still
        # establish that month; each row keeps its own date.
        if not service_date:  # the strict labeled reader above already accepted any day-first form
            service_date = next(iter(labeled_values)).isoformat() if labels_clean and len(labeled_values) == 1 else ""
        label_month = consistent_month(labeled_values) if labels_clean else None
        title_month = None
    else:
        label_month = None
        title_month = None if service_date or 1 in uncertain_pdf_pages else title_page_month(source)
    evidence_month = title_month or label_month
    if (evidence_month is None and not service_date and not labeled_service
            and source.suffix not in (".csv", ".xlsx")):
        # Fully written body dates that all share one month establish that
        # month without inventing a day. Spreadsheet row dates stay per-row
        # data governed by contribution receipts; garbled service labels stay
        # with a person.
        evidence_month = consistent_month(body_dates(metadata_text))
    return replace(source, notices=notices, classification=classification, confidence="medium" if len(hits) == 1 else "low",
                   service_month=f"{evidence_month[0]:04d}-{evidence_month[1]:02d}" if evidence_month else "",
                   vendor=labeled("vendor|contractor|service company"), facility=facility,
                   service_date=service_date, work_order=labeled("job(?: number)?|wo(?: number)?|work order"),
                   tags=tuple(v.strip() for v in re.split(r"[,;]", labeled("equipment tags?|asset tags?")) if v.strip()),
                   actions=actions, findings=lines(r"\b(findings?|observed)\b", "findings"),
                   recommendations=lines(r"\brecommend", "recommendations"), follow_ups=lines(r"\b(follow.up|pending|scheduled)\b", "follow_ups"),
                   quotes=lines(r"\b(quoted|quotation|quote amount)\b"), out_of_limit=lines(r"\b(out.of.(?:limit|range)|above limit|below limit)\b"))


class _PlainHTML(HTMLParser):
    _BLOCKS = frozenset(("p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6",
                         "blockquote", "pre", "dt", "dd", "table", "ul", "ol", "dl"))

    def __init__(self):
        super().__init__()
        self.parts, self.hidden = [], 0
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        if not self.hidden:
            if tag in self._BLOCKS or tag in ("br", "hr"):
                self.parts.append("\n")
            elif tag in ("td", "th"):
                # Cells must not concatenate numbers or source field labels.
                # Start tags also cover HTML's optional closing cell tags.
                self.parts.append("\t")
    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)
        elif not self.hidden and tag in self._BLOCKS:
            self.parts.append("\n")
    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _plain_html(value: str) -> str:
    reader = _PlainHTML()
    reader.feed(value)
    return "".join(reader.parts)


def _email(raw: bytes) -> tuple[str, tuple[tuple[str, bytes], ...], tuple[str, ...]]:
    message = BytesParser(policy=policy.default).parsebytes(raw)
    body = message.get_body(preferencelist=("plain", "html"))
    text = body.get_content() if body else ""
    if body and body.get_content_type() == "text/html":
        text = _plain_html(text)
    headers = "\n".join(f"{'Message date' if key == 'Date' else key}: {message.get(key, '')}" for key in ("Subject", "Date"))
    attachments, notices = [], []
    def direct_parts(part):
        # walk() descends through message/rfc822 attachments even when its
        # wrapper was skipped. Files in a forwarded email belong to that
        # forwarded original and require deliberate, separate import.
        if part.get_content_type() == "message/rfc822":
            notices.append("Nested email retained in the original; save its attachments separately.")
            return
        if part.is_multipart():
            for child in part.iter_parts():
                yield from direct_parts(child)
            return
        yield part

    for item in direct_parts(message):
        filename = item.get_filename()
        if filename:
            if len(attachments) >= MAX_SOURCES:
                raise ValueError("Too many email attachments; split this message before processing.")
            try:
                payload = item.get_payload(decode=True) or b""
            except (ValueError, OSError, LookupError, UnicodeError):
                # Keep one placeholder in the queue so the next attachment
                # retains its exact ordinal and gets processed independently.
                payload = b""
                notices.append(f"Email attachment {len(attachments) + 1} could not be decoded; save that item separately.")
            if item.defects:
                payload = b""
                notices.append(f"Email attachment {len(attachments) + 1} has invalid MIME encoding; save that item separately.")
            attachments.append((Path(filename.replace("\\", "/")).name, payload))
    return headers + "\n\n" + str(text), tuple(attachments), tuple(notices)


def _msg(raw: bytes) -> tuple[str, tuple[tuple[str, bytes], ...], tuple[str, ...]]:
    import olefile
    with olefile.OleFileIO(BytesIO(raw), raise_defects=olefile.DEFECT_INCORRECT) as msg:
        paths = msg.listdir()
        if len(paths) > 3000:
            raise ValueError("MSG contains too many property streams.")
        def read(path):
            if not msg.exists(path):
                return b""
            if msg.get_size(path) > MAX_FILE_BYTES:
                raise ValueError(f"MSG attachment/property exceeds {byte_limit_label(MAX_FILE_BYTES)}. Use a smaller attachment copy.")
            return msg.openstream(path).read()
        def string(prefix, tag):
            unicode = read([*prefix, "__substg1.0_" + tag + "001F"])
            if unicode:
                return unicode.decode("utf-16-le", errors="replace").rstrip("\x00")
            return read([*prefix, "__substg1.0_" + tag + "001E"]).decode("cp1252", errors="replace").rstrip("\x00")
        text = string([], "1000")
        notices = []
        if not text:
            html = read(["__substg1.0_10130102"])
            if html:
                text = _plain_html(html.decode("utf-8", errors="replace"))
            else:
                notices.append("MSG has no readable plain/HTML body. Review the original or paste its text; compressed RTF is not executed.")
        text = "Subject: " + string([], "0037") + "\n\n" + text
        attachments = []
        folders = sorted({p[0] for p in paths if p[0].startswith("__attach_version1.0_")})
        for index, folder in enumerate(folders, 1):
            if len(attachments) >= MAX_SOURCES:
                raise ValueError("Too many MSG attachments; split this message before processing.")
            filename = ""
            try:
                filename = string([folder], "3707") or string([folder], "3704")
                payload = read([folder, "__substg1.0_37010102"])
            except (ValueError, OSError, LookupError, UnicodeError):
                # One defective attachment property must not discard the
                # envelope or any preceding/following valid siblings.
                notices.append(f"MSG attachment {index} could not be read; save that item separately from the original.")
                attachments.append((Path(filename.replace("\\", "/")).name if filename else
                                    f"unreadable-attachment-{index}.msg", b""))
                continue
            if payload and filename:
                attachments.append((Path(filename.replace("\\", "/")).name, payload))
            else:
                notices.append(f"MSG attachment {index} has no readable file data or name; review it in the original.")
                attachments.append((Path(filename.replace("\\", "/")).name if filename else
                                    f"unreadable-attachment-{index}.msg", b""))
        return text, tuple(attachments), tuple(notices)


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


def _table(name, records, *, strict_columns=False, csv_headerless=False,
           preserve_worksheet_rows=False) -> SourceTable:
    rows, positions, cells = [], [], 0
    for physical_row, record in enumerate(records, 1):
        row = tuple(_cell(v) for v in record)
        cells += len(row)
        filled = any(c != "" for c in row)
        if strict_columns and filled and rows and len(row) != len(rows[0]):
            # A bare '12,345.67' in a comma-separated file becomes two
            # cells and could move a price into a nonprice client column.
            # Do not guess how to rejoin columns or silently trim cells.
            # Checked before the budget: a separator its own rows contradict
            # is malformed, so it cannot veto the consistent reading by size.
            raise ValueError(
                "CSV rows have different column counts. Quote any values "
                "containing commas (for example, a monetary amount), then upload again."
            )
        if len(rows) >= MAX_TABLE_ROWS or cells > MAX_TABLE_CELLS or len(row) > 200:
            raise ValueError("Spreadsheet exceeds the row/column review budget; export a smaller date range.")
        if filled:
            rows.append(row)
            if preserve_worksheet_rows:
                positions.append(physical_row)
    if not rows:
        raise ValueError("Spreadsheet has no nonempty rows.")
    width = max(map(len, rows))
    if csv_headerless and _csv_first_row_is_data(rows[0]):
        # A definite first data record is not a heading. Keep its *original*
        # physical cells, including blanks, duplicated values and leading 0s.
        # Generic headings require explicit physical-position mapping before
        # a work-order fact can enter the report.
        return SourceTable(name, tuple(f"Column {i + 1}" for i in range(width)),
                           tuple(row + ("",) * (width - len(row)) for row in rows))
    columns = []
    for i in range(width):
        value = rows[0][i] if i < len(rows[0]) else ""
        title = value.strip() or f"Column {i+1}"
        base, count = title, 2
        while title in columns:
            title = f"{base} ({count})"
            count += 1
        columns.append(title)
    return SourceTable(name, tuple(columns), tuple(r + ("",) * (width - len(r)) for r in rows[1:]),
                       worksheet_header_row=positions[0] if positions else 0,
                       worksheet_row_numbers=tuple(positions[1:]))


_CSV_DATA_STATES = {
    "open", "pending", "inprogress", "notstarted", "unresolved",
    "awaitingparts", "completed", "complete", "closed", "finished", "done",
}
_CSV_HEADER_LABELS = {
    "workorder", "workorderid", "workordernumber", "wonumber", "wo",
    "ticketnumber", "status", "currentstatus", "workorderstatus",
    "date", "workdate", "servicedate", "receiveddate", "facility", "site",
    "location", "building", "hospital",
}
_CSV_DATA_DATE = re.compile(
    r"(?:19|20)\d{2}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?"
    r"|\d{1,2}[/-]\d{1,2}[/-]\d{4}"
)
_CSV_ID_VALUE = re.compile(r"(?:[A-Za-z]{1,12}[-_:/ ]*)?\d{1,18}(?:[-_:/]\d{1,18})?")


def _csv_first_row_is_data(row) -> bool:
    """Only promote strongly identified headerless CMMS records.

    An arbitrary unlabeled table cannot be guessed safely; it retains the
    existing header interpretation. A date with either a recognized work-order
    state or a position-one order identifier can preserve the first record as
    data; neither condition is permission to choose field mappings or a site.
    """
    if len(row) < 3:
        return False
    words = tuple(re.sub(r"[^a-z0-9]", "", str(cell).casefold()) for cell in row)
    if any(word in _CSV_HEADER_LABELS for word in words):
        return False
    values = tuple(str(cell).strip() for cell in row)
    # Unknown/deferred status is precisely the sort of value that must stay
    # visible for correction, not disappear as a mistaken heading.
    return (any(_CSV_DATA_DATE.fullmatch(value) for value in values)
            and (any(word in _CSV_DATA_STATES for word in words)
                 or bool(_CSV_ID_VALUE.fullmatch(values[0]))))


def _csv_unicode_encoding(raw: bytes) -> str | None:
    """Honor only explicit signatures; UTF-32 LE shares UTF-16 LE's prefix."""
    if raw.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return "utf-32"
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    return None


def _csv_table(text: str) -> SourceTable:
    """Select only a uniquely consistent CSV dialect within the review budget.

    Sniffer can reject a valid delimiter when quoted cells contain that same
    separator or a newline. Probe the four already-supported separators with
    strict RFC-style double-quote handling over the *whole* source instead of
    treating a failed sample sniff as proof of comma CSV. A one-column table
    is legitimate only if every dialect agrees and none reports malformed
    rows; it is not a fallback for an inconsistent multi-column export.
    """
    candidates = []
    single_column = None
    malformed = False
    over_budget = None
    inconsistent_columns = None
    for delimiter in (",", ";", "\t", "|"):
        try:
            table = _table("CSV", csv.reader(
                StringIO(text, newline=""), delimiter=delimiter,
                quotechar='"', doublequote=True, strict=True,
            ), strict_columns=True, csv_headerless=True)
        except csv.Error:
            malformed = True
            continue
        except ValueError as exc:
            if "review budget" in str(exc):
                # An alternate separator cannot bypass row/cell/column limits.
                over_budget = exc
            elif "different column counts" in str(exc):
                inconsistent_columns = exc
                malformed = True
            else:
                malformed = True
            continue
        if len(table.columns) > 1:
            candidates.append((delimiter, table))
        elif single_column is None:
            single_column = table
    if over_budget is not None:
        raise over_budget
    if len(candidates) == 1:
        return candidates[0][1]
    if len(candidates) > 1:
        labels = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}
        choices = ", ".join(labels[delimiter] for delimiter, _ in candidates)
        raise ValueError(
            f"CSV delimiter is ambiguous ({choices}). Export with one consistent "
            "delimiter and quote values that contain separators, then upload again."
        )
    if inconsistent_columns is not None:
        raise inconsistent_columns
    if malformed or single_column is None:
        raise ValueError(
            "CSV delimiter or quoting could not be determined from consistent "
            "columns. Export with one delimiter and quote fields containing "
            "separators or newlines, then upload again."
        )
    return single_column


def _cached_empty_formula_strings(raw: bytes, worksheet_path: str | None) -> frozenset[str]:
    """Return formula cells whose saved result is an explicit empty string.

    Excel and LibreOffice store ``=IF(A2="","",A2)`` with ``t="str"`` and an
    empty ``<v>``. openpyxl's data-only view returns None both for that cell
    and for a formula with no saved result, so only the stored XML separates a
    trusted cached blank from a missing result. Nothing is evaluated here. An
    unknown worksheet part returns nothing: every such cell stays untrusted.
    """
    from zipfile import ZipFile

    from openpyxl.xml.constants import SHEET_MAIN_NS
    from openpyxl.xml.functions import iterparse
    cell_tag, formula_tag, value_tag, row_tag = (
        f"{{{SHEET_MAIN_NS}}}{name}" for name in ("c", "f", "v", "row"))
    found = set()
    with ZipFile(BytesIO(raw)) as archive:
        if not worksheet_path or worksheet_path not in archive.namelist():
            return frozenset()
        with archive.open(worksheet_path) as part:
            for _event, element in iterparse(part):
                if element.tag == cell_tag:
                    stored = element.find(value_tag)
                    if (element.get("t") == "str" and element.get("r")
                            and element.find(formula_tag) is not None
                            and stored is not None and not stored.text):
                        found.add(element.get("r").upper())
                    element.clear()
                elif element.tag == row_tag:
                    element.clear()
    return frozenset(found)


# Names of worksheets one parse left unread, for the upload's notice.
_OVERSIZED_SHEETS: ContextVar[list | None] = ContextVar("oversized_worksheets", default=None)


def _over_sheet_budget(rows: int, columns: int) -> bool:
    return rows > MAX_TABLE_ROWS or columns > 200 or rows * columns > MAX_TABLE_CELLS


def _used_extent(sheet) -> tuple[int, int]:
    """Last row and column holding a value, streamed without keeping rows.

    Excel often records a formatted range far past the data. The declared
    dimension then overstates the cells to review by thousands of rows.
    """
    last_row = last_column = 0
    for number, row in enumerate(sheet.iter_rows(values_only=True), 1):
        filled = [index for index, value in enumerate(row, 1) if value not in (None, "")]
        if filled:
            last_row, last_column = number, max(last_column, filled[-1])
    return last_row, last_column


def _spreadsheet(raw: bytes, suffix: str) -> tuple[SourceTable, ...]:
    if suffix == ".csv":
        encoding = _csv_unicode_encoding(raw)
        if encoding:
            try:
                text = raw.decode(encoding)
            except UnicodeDecodeError as exc:
                raise ValueError("CSV Unicode encoding could not be read. Export a fresh UTF-8 CSV copy.") from exc
        else:
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("cp1252")
        return (_csv_table(text),)
    from app.monthly_report_xlsx_currency import currency_evidence_value, preserve_currency_number_types
    # Enforce compressed-package and expanded-part budgets before either
    # read-only workbook view decodes XML or shared strings.
    from zipfile import ZipFile
    try:
        archive = ZipFile(BytesIO(raw))
    except BadZipFile as exc:
        raise ValueError("Workbook is not a valid XLSX package. Export a fresh XLSX or CSV copy.") from exc
    with archive as z:
        infos = z.infolist()
        names = [part.filename for part in infos]
        if len(set(names)) != len(names):
            raise ValueError("Workbook contains duplicate package parts. Export a fresh XLSX or CSV copy.")
        if (any(name.startswith("/") or "\\" in name or ".." in name.split("/") for name in names)
                or any(part.flag_bits & 1 for part in infos)
                or any("vbaproject" in name.casefold() for name in names)):
            raise ValueError("Workbook has unsafe package parts. Export a macro-free XLSX copy.")
        if len(infos) > MAX_WORKBOOK_PARTS:
            raise ValueError(f"Workbook exceeds {MAX_WORKBOOK_PARTS:,} package parts. Upload the required sheets separately.")
        if sum(part.file_size for part in infos) > MAX_WORKBOOK_BYTES:
            raise ValueError(f"Expanded workbook exceeds the {byte_limit_label(MAX_WORKBOOK_BYTES)} safe parsing budget. Upload the required sheets separately.")
        if any(part.file_size > MAX_WORKBOOK_PART_BYTES for part in infos):
            raise ValueError(f"A workbook part exceeds the {byte_limit_label(MAX_WORKBOOK_PART_BYTES)} safe parsing budget. Export the required cells as CSV or a smaller workbook.")
    workbook = formula_workbook = None
    try:
        # Openpyxl never evaluates formulas. A separate read-only formula view
        # identifies which blank/error values are NOT trusted cached results.
        workbook = load_workbook(BytesIO(raw), read_only=True, data_only=True, keep_links=False)
        formula_workbook = load_workbook(BytesIO(raw), read_only=True, data_only=False, keep_links=False)
        if len(workbook.worksheets) > MAX_WORKSHEETS:
            raise ValueError(f"Workbook exceeds {MAX_WORKSHEETS:,} worksheets; upload the required sheets separately.")
        preserve_currency_number_types(workbook)
        tables, total, oversized = [], 0, []
        for sheet, formula_sheet in zip(workbook.worksheets, formula_workbook.worksheets):
            rows, columns = sheet.max_row or 0, sheet.max_column or 0
            if _over_sheet_budget(rows, columns):
                rows, columns = _used_extent(sheet)
                if _over_sheet_budget(rows, columns):
                    # One oversized sheet no longer refuses the whole workbook;
                    # it is left unread and named, and the others are reviewed.
                    oversized.append(sheet.title)
                    continue
            if total + rows * columns > MAX_TABLE_CELLS:
                raise ValueError("Workbook cells exceed the total review budget.")
            missing, missing_count, cached_empty = [], 0, None

            def records(rows=rows, columns=columns):
                nonlocal missing_count, cached_empty
                bounds = {"max_row": rows, "max_col": columns} if rows and columns else {}
                for row, formula_row in zip(sheet.iter_rows(**bounds), formula_sheet.iter_rows(**bounds)):
                    converted = []
                    for cell, original in zip(row, formula_row):
                        value = cell.value
                        if original.data_type == "f" and value is None and cell.data_type == "str":
                            # The data-only view also returns None for a saved
                            # empty-string result; only the stored XML differs.
                            if cached_empty is None:
                                cached_empty = _cached_empty_formula_strings(
                                    raw, getattr(sheet, "_worksheet_path", None))
                            if original.coordinate in cached_empty:
                                value = ""
                        if original.data_type == "f" and (value is None or cell.data_type == "e"):
                            missing_count += 1
                            if len(missing) < 16:
                                missing.append(original.coordinate)
                            value = None  # Never turn an uncached/error formula into a result.
                        converted.append(currency_evidence_value(value, cell.number_format))
                    yield tuple(converted)

            try:
                table = _table(sheet.title, records(), preserve_worksheet_rows=True)
            except ValueError as exc:
                if str(exc) == "Spreadsheet has no nonempty rows.":
                    if missing_count:
                        places = ", ".join(missing)
                        raise ValueError(f"Worksheet {sheet.title} has no trusted cached formula values ({places}); recalculate and save the original workbook.") from exc
                    continue
                raise
            total += rows * columns
            if total > MAX_TABLE_CELLS:
                raise ValueError("Workbook cells exceed the total review budget.")
            tables.append(replace(table, hidden=sheet.sheet_state != "visible",
                                  missing_formula_cache_count=missing_count,
                                  missing_formula_cache_cells=tuple(missing)))
        if not tables:
            if oversized:
                raise ValueError("Worksheet dimensions exceed the review budget.")
            raise ValueError("Workbook has no nonempty worksheets.")
        named = _OVERSIZED_SHEETS.get()
        if named is not None:
            named.extend(oversized)
        return tuple(tables)
    except (XMLParseError, XMLSyntaxError) as exc:
        raise ValueError("Workbook XML could not be read. Export a fresh XLSX or CSV copy.") from exc
    except TypeError as exc:
        raise ValueError("Workbook structure could not be read. Export a fresh XLSX or CSV copy.") from exc
    finally:
        if formula_workbook is not None:
            formula_workbook.close()
        if workbook is not None:
            workbook.close()


def _cached_extraction(data, digest, suffix):
    """Decode only disposable extraction records, without coercing bad JSON shapes."""
    def sequence(value):
        if not isinstance(value, list):
            raise ValueError("Invalid source extraction cache sequence.")
        return value

    for name in ("client_page_policy", "native_action_policy", "vendor_passage_policy", "csv_dialect_policy", "csv_headerless_policy"):
        if type(data.get(name, 0)) is not int or data.get(name, 0) < 0:
            raise ValueError("Invalid source extraction cache policy.")
    record = data["source"]
    if not isinstance(record, dict):
        raise ValueError("Invalid source extraction cache record.")
    source = library.source_from_dict(record)
    if (source.id, source.sha256, source.suffix) != (digest, digest, suffix):
        raise ValueError("Source extraction cache identity changed.")
    for name, value in asdict(source).items():
        # The current serializer already validates this optional typed record.
        # It is neither text nor a sequence; legacy caches may omit it.
        if name == "financial_source_review":
            continue
        if name == "attachment_index":
            if type(value) is not int or value < 0:
                raise ValueError("Invalid attachment position in source cache.")
            continue
        if isinstance(value, tuple):
            sequence(record.get(name, []))
        elif not isinstance(value, str):
            raise ValueError("Invalid source extraction cache text.")
    if any(not isinstance(text, str) for name in ("tags", "page_texts", "notices")
           for text in getattr(source, name)):
        raise ValueError("Invalid source extraction cache text.")
    if any(type(page) is not int or not 1 <= page <= len(source.page_texts)
           for name in ("selected_pages", "needs_vision") for page in getattr(source, name)):
        raise ValueError("Invalid source extraction cache page.")
    for name in ("captions", "client_page_reviews", "client_page_exclusions",
                 "client_page_include_overrides"):
        if any(not isinstance(pair, list) or len(pair) != 2 or type(pair[0]) is not int
               or not isinstance(pair[1], str) for pair in record.get(name, [])):
            raise ValueError("Invalid source extraction cache page metadata.")
    tables = []
    for table in sequence(data.get("tables", [])):
        columns = sequence(table["columns"])
        rows = sequence(table["rows"])
        if (not isinstance(table["name"], str) or any(not isinstance(title, str) for title in columns)
                or any(len(sequence(row)) != len(columns) or any(not isinstance(cell, str) for cell in row)
                       for row in rows)):
            raise ValueError("Invalid source extraction cache table.")
        hidden = table.get("hidden", False)
        missing_count = table.get("missing_formula_cache_count", 0)
        missing_cells = table.get("missing_formula_cache_cells", [])
        header_row = table.get("worksheet_header_row", 0)
        worksheet_rows = table.get("worksheet_row_numbers", [])
        if (type(hidden) is not bool or type(missing_count) is not int
                or not 0 <= missing_count <= MAX_TABLE_CELLS
                or not isinstance(missing_cells, list) or len(missing_cells) > 16
                or any(not isinstance(cell, str) or not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}", cell)
                       for cell in missing_cells)
                or type(header_row) is not int or not 0 <= header_row <= MAX_TABLE_ROWS
                or not isinstance(worksheet_rows, list)
                or any(type(n) is not int or not 1 <= n <= MAX_TABLE_ROWS for n in worksheet_rows)
                or (not header_row and bool(worksheet_rows))
                or (header_row and (suffix != ".xlsx" or len(worksheet_rows) != len(rows)
                    or any(a >= b for a, b in zip((header_row, *worksheet_rows), worksheet_rows))))):
            raise ValueError("Invalid source extraction cache workbook provenance.")
        tables.append(SourceTable(table["name"], tuple(columns), tuple(tuple(row) for row in rows),
                                  hidden, missing_count, tuple(missing_cells), header_row, tuple(worksheet_rows)))
    if suffix in (".csv", ".xlsx") and (not tables or any(not table.columns for table in tables)):
        raise ValueError("Invalid source extraction cache table.")
    images = sequence(data.get("image_items", []))
    if any(not isinstance(pair, list) or len(pair) != 2 or type(pair[0]) is not int
           or not 1 <= pair[0] <= len(source.page_texts) or not isinstance(pair[1], str) for pair in images):
        raise ValueError("Invalid source extraction cache image.")
    spans = sequence(data.get("ocr_spans", []))
    validated_spans = []
    for entry in spans:
        if (not isinstance(entry, list) or len(entry) != 5
                or type(entry[0]) is not int or not 1 <= entry[0] <= len(source.page_texts)
                or type(entry[1]) is not int or type(entry[2]) is not int
                or not 0 <= entry[1] < entry[2] <= len(source.page_texts[entry[0] - 1])
                or not isinstance(entry[3], (float, int)) or isinstance(entry[3], bool)
                or not 0 <= entry[3] <= 100 or not isinstance(entry[4], list)
                or len(entry[4]) != 4 or any(not isinstance(v, (float, int))
                                             or isinstance(v, bool) for v in entry[4])
                or not 0 <= entry[4][0] < entry[4][2]
                or not 0 <= entry[4][1] < entry[4][3]):
            raise ValueError("Invalid PDF OCR extraction cache span.")
        validated_spans.append((entry[0], entry[1], entry[2], float(entry[3]), tuple(entry[4])))
    docx_tables = []
    seen_items = set()
    for table in sequence(data.get("docx_tables", [])):
        if not isinstance(table, dict):
            raise ValueError("Invalid Word table inventory.")
        number, identity = table.get("item_number"), table.get("item_id")
        part, position, word_section = table.get("part"), table.get("position"), table.get("word_section")
        digests, roles = sequence(table.get("row_digests")), sequence(table.get("row_roles"))
        if (suffix != ".docx" or type(number) is not int or not 1 <= number <= len(source.page_texts)
                or number in seen_items or not isinstance(identity, str) or not identity
                or not isinstance(part, str) or not part.startswith("word/")
                or type(position) is not int or position < 0
                or type(word_section) is not int or word_section < 0
                or len(digests) != len(roles) or len(digests) > MAX_TABLE_CELLS
                or any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in digests)
                or any(not isinstance(value, str) or len(value) > 100 for value in roles)):
            raise ValueError("Invalid Word table inventory.")
        seen_items.add(number)
        docx_tables.append(DocxTableInventory(number, identity, part, position, word_section,
                                              tuple(digests), tuple(roles)))
    return SourceContent(source, tuple(tables), tuple(tuple(pair) for pair in images),
                         tuple(validated_spans), tuple(docx_tables))


def _same_source_bytes(path, raw):
    """Verify a cached original with bounded reads before skipping its republish."""
    library._qa_path_guard(path)
    if path.is_symlink():
        return False
    try:
        with path.open("rb") as stored:
            for offset in range(0, len(raw), 1024 * 1024):
                chunk = raw[offset:offset + 1024 * 1024]
                if stored.read(len(chunk)) != chunk:
                    return False
            matches = not stored.read(1)
    except FileNotFoundError:
        return False
    if matches:
        library._qa_path_guard(path)
    return matches


def ingest(profile: ReportProfile, filename: str, raw: bytes | StagedUpload, *,
           max_new_text: int | None = None, added: bool = False,
           _digests: ContentDigests | None = None) -> tuple[SourceContent, tuple[tuple[str, bytes], ...]]:
    """Verified input, one profile-scoped in-flight parse, atomic derived results.

    Caller enforces aggregate count/byte/text budgets; a streamed upload passes
    max_new_text so an over-budget extract is rejected before publication.
    added says that a person adds the file now: a scan whose pages once ran out
    of time is then read again. Opening a saved report keeps its stored reading.
    _digests is operation-owned: the exact immutable bytes object is retained
    until the caller's batch/recovery action ends; callers cannot supply a
    filename or unverified digest as authentication.
    """
    mark("upload_received")
    filename = Path(filename.replace("\\", "/")).name
    suffix = Path(filename).suffix.casefold()
    if suffix not in SUPPORTED:
        raise ValueError("Unsupported file type. Choose PDF, DOCX, XLSX, CSV, EML, MSG, TXT or a supported image.")
    staged = raw if isinstance(raw, StagedUpload) else None
    size = staged.size if staged is not None else len(raw)
    if not size:
        raise ValueError("This source file is empty. Choose a nonempty copy.")
    limit = file_size_limit(suffix)
    if size > limit:
        raise ValueError(source_size_error(suffix, limit))
    if _digests is not None and not isinstance(_digests, ContentDigests):
        raise TypeError("Only an operation-owned immutable digest cache can be supplied.")
    started = perf_counter()
    with span("hash_cache_lookup"):
        digest = (staged.sha256 if staged is not None
                  else _digests.digest(raw).hex() if _digests is not None
                  else hashlib.sha256(raw).hexdigest())
    # The lock is keyed by both the profile directory and exact source digest.
    # Separate sites never share extraction or mutable report state. The lock
    # also deduplicates in-flight parses in other worker processes on this disk.
    lock = _path(profile, digest, ".json").parent / ".parse-locks" / digest
    try:
        with _parse_lock(lock):
            result = _ingest_locked(profile, filename, raw, digest, suffix,
                                    staged=staged, size=size, max_new_text=max_new_text, added=added)
        parse_manifest.qa_stage("ingest", started, "complete")
        return result
    finally:
        # PyMuPDF's process-wide store retains ~45 MiB per 48-page photographic
        # PDF and never releases it; drop it at the operation boundary so a
        # long-running capped server does not eat its own preview headroom.
        # Function-level import: this module must not gain an import-time cycle.
        from app.monthly_report_render_jobs import release_pdf_store
        release_pdf_store()


@contextmanager
def _parse_lock(directory: Path):
    """Exclusive in-flight parse of one digest that leaves no lock residue.

    A finished parse removes its lock file, so a caller that opened that file
    while waiting holds a lock nobody else can see once it gets it. Each caller
    therefore checks, after locking, that the path still names the file it
    locked, and locks the current file otherwise. The holder removes the file
    while it still holds it, so every waiter on that file retries.
    """
    if os.name == "nt":  # No POSIX locks: keep the library's lock and cleanup.
        try:
            with library._locked(directory):
                yield
        finally:
            for remove in ((directory / ".write-lock").unlink, directory.rmdir, directory.parent.rmdir):
                try:
                    remove()
                except OSError:
                    pass
        return
    import fcntl
    library._qa_path_guard(directory)
    path = directory / ".write-lock"
    try:
        while True:
            directory.mkdir(parents=True, exist_ok=True)
            try:
                handle = path.open("a+b")
            except FileNotFoundError:  # A finishing holder removed the directory.
                continue
            with handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    named = os.stat(path)
                except FileNotFoundError:
                    named = None
                held = os.fstat(handle.fileno())
                if named is None or (named.st_dev, named.st_ino) != (held.st_dev, held.st_ino):
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    continue
                try:
                    yield
                finally:
                    try:
                        path.unlink()
                    except FileNotFoundError:
                        pass
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            break
    finally:
        # Also when the parse failed: a rejected upload leaves nothing behind.
        # A directory another caller is using is not empty, so it stays.
        try:
            directory.rmdir()
            directory.parent.rmdir()
        except OSError:
            pass


def _ingest_locked(profile: ReportProfile, filename: str, raw: bytes | StagedUpload | None,
                   digest: str, suffix: str, *, staged: StagedUpload | None, size: int,
                   max_new_text: int | None, added: bool = False) -> tuple[SourceContent, tuple[tuple[str, bytes], ...]]:
    from app.monthly_report_content_policy import suggested_pages
    limit = file_size_limit(suffix)
    # A PDF parser can read the request-owned stage directly. Bind that file to
    # the admitted size and digest before even using a warm extraction cache.
    # Keep its identity to detect replacement or modification during parsing.
    staged_pdf_identity = (_verified_staged_pdf(staged)
                           if staged is not None and suffix == ".pdf" else None)
    with span("hash_cache_lookup"):
        path, cache = _path(profile, digest, suffix), _path(profile, digest, ".json")
        stage = cache.with_name(digest + ".parse-stage.json")
        cache_started = perf_counter()
        attachments = ()
        # CSV policy requires bytes; warm cached non-CSV sources do not.
        if staged is not None:
            raw = staged.path.read_bytes() if suffix == ".csv" else None
        unicode_csv = suffix == ".csv" and _csv_unicode_encoding(raw) is not None
        # Every derived cache and parse checkpoint records these extraction
        # policies. Raising any of them invalidates both, never an original.
        policies = {"client_page_policy": 1, "native_action_policy": 1, "vendor_passage_policy": 8,
            "native_header_policy": 1, "job_summary_policy": 2,
            **({"docx_inventory_policy": 1} if suffix == ".docx" else {}),
            **({"pdf_scan_policy": 1, "pdf_reader_policy": 1, "local_ocr_policy": 1} if suffix == ".pdf" else {}),
            **({"jpeg_frame_policy": 1} if suffix in (".jpg", ".jpeg") else {}),
            **({"xlsx_currency_policy": 1, "xlsx_provenance_policy": 2,
                "xlsx_row_coordinates_policy": 1} if suffix == ".xlsx" else {}),
            **({"csv_unicode_policy": 1} if unicode_csv else {}),
            **({"csv_dialect_policy": 1, "csv_headerless_policy": 1} if suffix == ".csv" else {})}
        cache_expired = cache.exists() and not parse_manifest.fresh(cache)
        rebuild_cache = cache_expired
        if cache.exists() and not cache_expired and path.exists() and suffix not in (".eml", ".msg"):
            library._qa_path_guard(cache)
            try:
                data = library._read(cache)
                content = _cached_extraction(data, digest, suffix)
                if "parse_manifest" in data and not parse_manifest.valid(
                        data["parse_manifest"], content, size):
                    raise ValueError("Source parse manifest or parser policy changed.")
            except (ValueError, TypeError, LookupError, AttributeError):
                # Cache damage is recoverable; a stale/foreign QA namespace is not.
                library._qa_path_guard(cache)
                content = None
            # Only previously cached one-column CSVs can retain the old failed
            # Sniffer fallback; already-correct multi-column caches stay warm.
            # This disposable-extraction refresh never alters saved human edits.
            old_csv_one_column = (suffix == ".csv" and content is not None
                                  and data.get("csv_dialect_policy") != 1
                                  and any(len(table.columns) == 1 for table in content.tables))
            # Older multi-column caches may have consumed a headerless first row.
            # Rebuild only that disposable view; keep correct legacy caches warm.
            old_csv_headerless = (suffix == ".csv" and content is not None
                                  and data.get("csv_headerless_policy") != 1
                                  and any(_csv_first_row_is_data(table.columns)
                                          for table in content.tables))
            # Provenance policy 1 also counted a saved empty-string formula
            # result as missing. Rebuild only caches that recorded missing
            # results; every other workbook cache stays warm.
            old_xlsx_missing = (suffix == ".xlsx" and content is not None
                                and data.get("xlsx_provenance_policy") == 1
                                and any(table.missing_formula_cache_count for table in content.tables))
            # Scanned pages used to run out of time on a shared processor. Such a
            # file is read once more when it is added again; other PDFs stay warm.
            old_scan_unread = (added and suffix == ".pdf" and content is not None
                               and data.get("local_ocr_policy") != 1
                               and pdf_reader.ran_out_of_time(content.source.notices))
            # Keep signed-Unicode migration independent of the delimiter policy.
            if (content is not None and not old_csv_one_column and not old_csv_headerless
                    and not old_xlsx_missing and not old_scan_unread
                    and (not unicode_csv or data.get("csv_unicode_policy") == 1)
                    and (suffix not in (".jpg", ".jpeg") or data.get("jpeg_frame_policy") == 1)
                    and (suffix != ".docx" or data.get("docx_inventory_policy") == 1)
                    and (suffix != ".xlsx" or (type(data.get("xlsx_currency_policy")) is int
                                              and data["xlsx_currency_policy"] == 1
                                               and type(data.get("xlsx_provenance_policy")) is int
                                               and data["xlsx_provenance_policy"] in (1, 2)))
                    and (suffix != ".pdf" or (data.get("vendor_passage_policy", 0) >= 8
                                               and data.get("pdf_scan_policy", 0) >= 1
                                               and data.get("pdf_reader_policy") == 1))):
                source = content.source
                if data.get("client_page_policy", 0) < 1 and suffix not in (".csv", ".xlsx"):
                    source = replace(source, selected_pages=suggested_pages(source))
                if data.get("native_action_policy", 0) < 1:
                    # This is the original extraction cache, never a reviewed draft.
                    source = replace(source, actions="\n".join(line for line, _ in native_action_lines(source))[:6000])
                # This is only disposable extraction, not any reviewed draft.
                # Refresh a warm cache without re-reading the original bytes.
                source = replace(source, facility=_native_site_evidence(source, profile, tables=content.tables) or "")
                if suffix == ".pdf" and data.get("native_header_policy") != 1:
                    # Refresh old disposable suggestions without decoding the
                    # original again. Saved report reviews are overlaid by the
                    # restore path and are not rewritten here.
                    from app.monthly_report_pre_model_routing import (
                        SERVICE_SUMMARY_HEADING, title_source_type,
                    )
                    from app.monthly_report_vendor_passages import passage_notice
                    titled, titles = title_source_type("\n".join(source.page_texts))
                    if titled == "Vendor service" and any(
                            SERVICE_SUMMARY_HEADING.match(line) for line in titles):
                        source = replace(source, classification=titled, confidence="medium")
                    metadata_text = "\n".join(value for number, value in
                        enumerate(source.page_texts, 1)
                        if passage_notice(number, reason="geometry") not in source.notices)
                    source = replace(source, service_date=_labeled_service_date(metadata_text))
                if (data.get("job_summary_policy") != 2
                        and source.classification in {"Reference only", "Proposal / quote"}
                        and source.page_texts
                        and any(line.strip().rstrip(":").strip().casefold() == "job summary"
                                for line in source.page_texts[0].splitlines()[:12])):
                    # Recompute the suggestion on the warm disposable extraction,
                    # never the operator's saved source metadata or placements.
                    suggestion = suggest_facts(replace(source, filename=filename), profile)
                    if suggestion.classification == "Vendor service":
                        source = replace(source, classification=suggestion.classification,
                                         confidence=suggestion.confidence)
                if suffix == ".pdf" and source.classification == "Water treatment":
                    # This is a disposable intake suggestion, never saved page decisions.
                    source = replace(source, selected_pages=suggested_pages(source))
                parse_manifest.qa_stage("extraction", cache_started, "hit", artifact=cache)
                return replace(content, source=replace(source, filename=filename)), ()
            rebuild_cache = True
    with span("parse"):
        if staged is None and (not rebuild_cache or not _same_source_bytes(path, raw)):
            library._atomic_write(path, raw)
        parse_manifest.qa_stage("extraction", cache_started, "miss")
        # A completed expensive parse survives a later suggestion/publish failure.
        # Never trust or replay an incomplete or wrong-policy checkpoint. Previously
        # damaged full caches deliberately get reparsed for existing recovery rules.
        checkpoint = None
        if (not rebuild_cache and not cache.exists() and stage.exists()
                and parse_manifest.fresh(stage, ttl_seconds=parse_manifest.DISK_STAGE_TTL_SECONDS)
                and suffix not in (".eml", ".msg")):
            library._qa_path_guard(stage)
            try:
                record = library._read(stage)
                if not parse_manifest.stage_valid(record, digest, suffix, policies=policies):
                    raise ValueError("Stale or corrupt source parse stage.")
                checkpoint = _cached_extraction(record, digest, suffix)
            except (ValueError, TypeError, LookupError, AttributeError):
                library._qa_path_guard(stage)
                checkpoint = None
        # DOCX and PDF read the stage; other parsers get one buffer after admission.
        if staged is not None and suffix not in (".docx", ".pdf") and raw is None and checkpoint is None:
            with staged.path.open("rb") as stream:
                raw = stream.read(limit + 1)
            if len(raw) != size:
                raise ValueError("The staged source changed while it was being read.")
        page_texts, needs_vision, tables, image_items, notices, docx_tables = [], [], (), [], [], []
        pdf_text_blocks = []
        pdf_ocr_spans = []
        jpeg_primary_page = None
        span_budget_exceeded = False
        extraction_started = perf_counter()
        if checkpoint is not None:
            parse_manifest.qa_stage("parse", cache_started, "stage_hit")
            # The checkpoint keeps the interrupted upload's filename. This
            # upload's name drives suggestions and the published cache.
            source = replace(checkpoint.source, filename=filename)
            tables, image_items = checkpoint.tables, list(checkpoint.image_items)
            pdf_ocr_spans = list(checkpoint.ocr_spans)
            docx_tables = list(checkpoint.docx_tables)
            if (suffix in ocr.SUPPORTED_IMAGE_SUFFIXES and suffix != ".mpo" and
                    "A color primary picture was identified; its auxiliary frame remains available for review." in source.notices):
                jpeg_primary_page = source.selected_pages[0] if len(source.selected_pages) == 1 else None
        elif suffix == ".pdf":
            pdf_input = (fitz.open(str(staged.path), filetype="pdf") if staged is not None
                         else fitz.open(stream=raw, filetype="pdf"))
            with pdf_input as pdf:
                if pdf.is_encrypted and not pdf.authenticate(""):
                    raise ValueError("PDF needs a password. Upload an unlocked copy.")
                if len(pdf) > MAX_PAGES:
                    raise ValueError(f"PDF exceeds {MAX_PAGES:,} pages; select a smaller document range.")
                ocr_attempts = 0
                ocr_deadline = time.monotonic() + pdf_reader.MAX_LOCAL_OCR_SECONDS
                extracted_chars = 0
                from app.monthly_report_vendor_passages import block_spans, MAX_VENDOR_BLOCK_SPANS, passage_notice
                for number, page in enumerate(pdf, 1):
                    # Ligatures/zero-width marks are made plain here and in every
                    # geometry reader that is compared with this page text.
                    native = normalize_extracted_text(page.get_text()).strip()
                    needs_ocr, review_notice = ocr._page_visual_decision(page, native_text=native)
                    reading = pdf_reader.read_page(
                        page, number, native_text=native,
                        needs_ocr=needs_ocr,
                        may_ocr=ocr_attempts < pdf_reader.MAX_LOCAL_OCR_PAGES,
                        deadline=ocr_deadline,
                    )
                    ocr_attempts += int(reading.attempted_ocr)
                    if reading.needs_vision or review_notice:
                        # Keep an image-backed page unreviewed even if it appears
                        # blank, has a searchable overlay or was read by local OCR:
                        # none of these is human proof.
                        needs_vision.append(number)
                    if reading.notice:
                        notices.append(reading.notice)
                    if review_notice:
                        notices.append(f"Page {number}: {review_notice}.")
                    text = reading.text
                    page_texts.append(text)
                    pdf_ocr_spans.extend(reading.ocr_spans)
                    extracted_chars += len(text)
                    if extracted_chars > ocr._MAX_EXTRACTED_CHARS:
                        raise ValueError(
                            f"PDF text exceeds {ocr._MAX_EXTRACTED_CHARS:,} characters; "
                            "keep within the text limit while retaining up to 500 pages."
                        )
                    if not span_budget_exceeded:
                        # Native paragraph proofs are invalid for OCR-augmented or
                        # reordered text unless geometry still tiles exactly.
                        geometry_uncertain = set()
                        spans = block_spans(page, text, number, ambiguous_pages=geometry_uncertain)
                        if geometry_uncertain:
                            notices.append(passage_notice(number, reason="geometry"))
                        if len(pdf_text_blocks) + len(spans) > MAX_VENDOR_BLOCK_SPANS:
                            # No partial-page certainty after exhausting metadata capacity.
                            # Raw original/page text and ordinary review remain available.
                            pdf_text_blocks.clear()
                            span_budget_exceeded = True
                        else:
                            pdf_text_blocks.extend(spans)
        elif suffix in ocr.SUPPORTED_IMAGE_SUFFIXES:
            from app.mpo_images import disguised_jpeg_inventory, frame_count
            # Camera files can be renamed with any supported image extension.
            # Inspect JPEG/MPO bytes rather than assuming a filename's codec.
            disguised = disguised_jpeg_inventory(raw) if suffix != ".mpo" else None
            if suffix == ".mpo" or disguised is not None:
                count, jpeg_primary_page = (frame_count(raw), None) if suffix == ".mpo" else disguised
                for index in range(count):
                    try:
                        normalize_report_image(raw, ".mpo", frame_index=index,
                                               contract=profile.contract, key=profile.key)
                    except (OSError, EOFError, SyntaxError) as exc:
                        # Pillow can report truncated MPO raster data only when a
                        # selected frame is decoded, after its header inventory.
                        raise ValueError("MPO image data is damaged or truncated. Export a fresh copy.") from exc
                page_texts, needs_vision = [""] * count, list(range(1, count + 1))
                notices.append("MPO pictures are separate source pages in their original order; review each picture before inclusion.")
                if jpeg_primary_page is not None:
                    notices.append("A color primary picture was identified; its auxiliary frame remains available for review.")
            else:
                try:
                    normalize_report_image(raw, suffix,  # Validate before caching or paid work.
                                           contract=profile.contract, key=profile.key)
                except (OSError, EOFError, SyntaxError) as exc:
                    # These exceptions originate inside the bounded image decoder,
                    # not the surrounding original/cache storage operations. Do not
                    # mislabel invalid image bytes as a transient storage outage.
                    raise ValueError("Image data is damaged or unreadable. Export a fresh copy.") from exc
                page_texts, needs_vision = [""], [1]
        elif suffix == ".txt":
            page_texts = [raw.decode("utf-8-sig")]
        elif suffix in (".csv", ".xlsx"):
            oversized = []
            token = _OVERSIZED_SHEETS.set(oversized)
            try:
                tables = _spreadsheet(raw, suffix)
            finally:
                _OVERSIZED_SHEETS.reset(token)
            page_texts = ["\n".join(["\t".join(t.columns), *("\t".join(r) for r in t.rows)]) for t in tables]
            if suffix == ".xlsx":
                notices.append("Workbook values use stored formula results; formulas are never executed. Missing cached results remain blank.")
                if oversized:
                    notices.append("Worksheets too large to review were not read: " + ", ".join(oversized)
                                   + ". Upload the rows you need from them as a separate CSV or smaller workbook.")
                hidden = [table.name for table in tables if table.hidden]
                if hidden:
                    notices.append("Hidden worksheets retained for explicit review, not automatic totals: "
                                   + ", ".join(hidden) + ".")
                missing_count = sum(table.missing_formula_cache_count for table in tables)
                if missing_count:
                    examples = ", ".join(f"{table.name}!{cell}" for table in tables
                                         for cell in table.missing_formula_cache_cells[:3])
                    notices.append(f"{missing_count} formula cells without trusted cached results "
                                   f"({examples}); recalculate and save the source workbook before accepting these cells.")
        elif suffix == ".docx":
            inspected = inspect_docx(staged.path if staged is not None else path)
            for number, item in enumerate(inspected.items, 1):
                page_texts.append(item.text or "\n".join("\t".join(r) for r in item.rows))
                if item.kind == "unsupported":
                    notices.append(f"Item {number}: {item.note or 'This original item could not be read.'}")
                elif item.note == "Unplaced package asset; confirm whether it belongs in this report.":
                    notices.append(f"Item {number}: {item.note}")
                if item.kind == "image":
                    image_items.append((number, item.id))
                    needs_vision.append(number)
                if item.kind == "table":
                    # Preserve each original row occurrence, including headers
                    # and repeats. The digest binds the exact cells without a
                    # second copy of potentially large or private source text.
                    row_digests = tuple(hashlib.sha256(json.dumps(
                        (index, row), ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
                        for index, row in enumerate(item.rows))
                    roles = tuple(item.table_row_roles[index] if index < len(item.table_row_roles) else ""
                                  for index in range(len(item.rows)))
                    docx_tables.append(DocxTableInventory(number, item.id, item.part, item.position,
                                                          item.word_section, row_digests, roles))
            notices.extend(inspected.notices)
            # Only this new inspection route has retained every unsupported-item
            # notice. Old cached records keep their broader artwork-review notice.
            notices.append("DOCX selections are extracted items, not Word page numbers.")
        else:
            text, attachments, extra = _email(raw) if suffix == ".eml" else _msg(raw)
            page_texts = [text]
            notices.extend(extra)
        if staged_pdf_identity is not None:
            # Do not persist an extraction or a resumable checkpoint from a
            # stage that changed while the PDF engine was reading it.
            _verified_staged_pdf(staged, expected=staged_pdf_identity)
        if checkpoint is None:
            record_span("source_extraction", perf_counter() - extraction_started)
            extracted_chars = sum(map(len, page_texts))
            if extracted_chars > ocr._MAX_EXTRACTED_CHARS:
                raise ValueError(f"Source text exceeds {ocr._MAX_EXTRACTED_CHARS:,} characters; split the input before reading.")
            if max_new_text is not None and extracted_chars > max_new_text:
                raise ValueError(f"Total extracted text exceeds {MAX_REPORT_TEXT:,} characters. Remove unused sources or split the report.")
            source = ReportSource(digest, filename, digest, suffix, page_texts=tuple(page_texts),
                                  pdf_text_blocks=tuple(pdf_text_blocks),
                                  selected_pages=((jpeg_primary_page,) if jpeg_primary_page is not None else
                                                  tuple(range(1, len(page_texts)+1))),
                                  needs_vision=tuple(needs_vision), notices=tuple(notices))
            if suffix not in (".eml", ".msg"):
                # The source is already stored and the expensive decode completed.
                # An interrupted publication leaves only a disposable checkpoint.
                parsed = SourceContent(source, tables, tuple(image_items), tuple(pdf_ocr_spans), tuple(docx_tables))
                library._atomic_write(stage, library._store_json_bytes(
                    parse_manifest.stage_record(parsed, policies=policies)))
            parse_manifest.qa_stage("parse", extraction_started, "complete")
        elif max_new_text is not None and sum(map(len, source.page_texts)) > max_new_text:
            # A resumed checkpoint meets the same aggregate text budget.
            raise ValueError(f"Total extracted text exceeds {MAX_REPORT_TEXT:,} characters. Remove unused sources or split the report.")
        if suffix not in (".csv", ".xlsx"):
            source = replace(source, selected_pages=((jpeg_primary_page,) if jpeg_primary_page is not None
                                                      else suggested_pages(source)))
        with measure_span("source_mapping"):
            source = suggest_facts(source, profile, tables=tables)
            if suffix == ".pdf" and source.classification == "Water treatment":
                source = replace(source, selected_pages=suggested_pages(source))
        content = SourceContent(source, tables, tuple(image_items), tuple(pdf_ocr_spans), tuple(docx_tables))
        if staged is not None:
            # Publish only after extraction and aggregate-text validation.
            from app.monthly_report_streamed_upload import publish_staged_original
            publish_staged_original(path, staged)
        library._atomic_write(cache, library._store_json_bytes({"schema": 1, **policies,
            "parse_manifest": parse_manifest.make(content, size), **asdict(content)}))
        parse_manifest.qa_stage("publish", cache_started, "complete", artifact=cache)
        # Stages are transient and do not double persistent cache disk occupancy.
        try:
            stage.unlink(missing_ok=True)
        except OSError:
            pass
        return content, attachments



def _verified_staged_pdf(staged: StagedUpload, *, expected=None):
    """Verify a request-owned PDF without an upload-sized allocation.

    The state comparison catches replacement or same-size modification during
    extraction, while the digest proves the bytes match the admitted receipt.
    Linux stages are anonymous descriptor paths, so symlinks are intentional.
    """
    def identity(stat):
        return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)

    with staged.path.open("rb") as stream:
        before = identity(os.fstat(stream.fileno()))
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        after = identity(os.fstat(stream.fileno()))
    named = identity(staged.path.stat())
    if (before != after or after != named or before[2] != staged.size
            or digest != staged.sha256 or (expected is not None and before != expected)):
        raise ValueError("Staged PDF changed or failed integrity verification.")
    return before


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _verified_original(profile, source) -> None:
    """Verify a saved duplicate without an upload-sized allocation."""
    path = _path(profile, source.sha256, source.suffix)
    library._qa_path_guard(path)
    if path.is_symlink() or path.stat().st_size > file_size_limit(source.suffix):
        raise ValueError("Saved source failed integrity verification.")
    if _file_sha256(path) != source.sha256:
        raise ValueError("Saved source failed integrity verification.")


def _discard_rejected(path, cache, digest, already_present, existing_cache, *,
                      stage=None, existing_stage=False):
    """Delete only what a just-rejected upload wrote (#284 owner decision).

    Rejected uploads are removed right away. Older files and accepted originals
    are never touched: a blob that existed before this attempt, a blob whose
    bytes no longer match the rejected upload, and a pre-existing cache all stay.
    """
    if not already_present:
        try:
            if path.is_file() and not path.is_symlink() and (
                    _file_sha256(path) == digest):
                path.unlink()
        except OSError:
            pass
    if not existing_cache:
        try:
            if not cache.is_symlink():
                cache.unlink(missing_ok=True)
        except OSError:
            pass
    # A rejected source must not leave its newly generated intermediate text
    # behind, while a checkpoint from an earlier attempt is never removed.
    if stage is not None and not existing_stage:
        try:
            if not stage.is_symlink():
                stage.unlink(missing_ok=True)
        except OSError:
            pass


def _retry_email_attachments(raw, source):
    """Re-read direct attachments from the same bounded, verified original."""
    if isinstance(raw, StagedUpload):
        limit = file_size_limit(source.suffix)
        if raw.size > limit:
            raise ValueError("The selected email exceeds its upload limit.")
        with raw.path.open('rb') as stream:
            data = stream.read(limit + 1)
        if len(data) != raw.size or hashlib.sha256(data).hexdigest() != source.sha256:
            raise ValueError("The selected email changed while reading its attachments.")
    else:
        # ingest_batch already computed this immutable byte string's digest.
        data = raw
    _, attachments, _ = _email(data) if source.suffix == '.eml' else _msg(data)
    return attachments


def _read_again(profile, known, raw, digests) -> SourceContent | None:
    """A report's own scan with the pages that ran out of time at first, or None when it stays as it is."""
    from app.monthly_report_read_again import with_read_pages
    if not pdf_reader.ran_out_of_time(known.source.notices):
        return None
    try:
        fresh, _ = ingest(profile, known.source.filename, raw, added=True, _digests=digests)
    except (ValueError, OSError, LookupError, RuntimeError, fitz.mupdf.FzErrorBase):
        return None
    return with_read_pages(known, fresh, profile)


def ingest_batch(profile: ReportProfile, files: tuple[tuple[str, bytes], ...], existing: tuple[SourceContent, ...] = (),
                 *, on_checkpoint=None, readable=frozenset()) -> tuple[tuple[SourceContent, ...], tuple[str, ...]]:
    """Read files and add them to the existing ones. A scan among the `readable` ids may get the text it still misses."""
    # One action-private digest tier, retaining immutable bytes under a fixed
    # 64-MiB budget; not a shared Streamlit/global mutable extraction object.
    digests = ContentDigests()
    sources = {c.source.sha256: c for c in existing}
    sizes, messages = 0, []
    counted_sizes = {}
    for item in existing:
        # Missing originals remain in the draft inventory and its output
        # dependency checks. They cannot prevent other files from being read.
        try:
            counted_sizes[item.source.sha256] = _path(profile, item.source.sha256, item.source.suffix).stat().st_size
            sizes += counted_sizes[item.source.sha256]
        except (ValueError, OSError):
            label = Path(item.source.filename.replace("\\", "/")).name
            messages.append(f"Saved source unavailable: {label}. Replace it before generating dependent content.")
    text_size = sum(len(t) for c in existing for t in c.source.page_texts)
    queue = [(name, raw, 0, "", 0, False) for name, raw in files]
    while queue:
        filename, raw, depth, parent_digest, attachment_index, rechecking = queue.pop(0)
        filename = Path(filename.replace("\\", "/")).name
        parent = sources.get(parent_digest) if parent_digest else None
        parent_label = parent.source.filename if parent else parent_digest[:12]
        label = (f"{filename} (attachment {attachment_index} of {parent_label})"
                 if parent_digest else filename)
        if depth > 1:
            # A previously imported equal byte string does not authorize this
            # distinct nested occurrence or its parentage.
            messages.append(f"Not read: {label}. Unsupported or nested attachment; retained in the original email.")
            continue
        digest = raw.sha256 if isinstance(raw, StagedUpload) else digests.digest(raw).hex()
        size = raw.size if isinstance(raw, StagedUpload) else len(raw)
        if digest in sources:
            # Re-uploading the identical accepted original can repair a missing
            # or corrupted stored copy without changing the report's reviewed
            # source identity, citations, or completed historical snapshots.
            existing_source = sources[digest].source
            try:
                # A repeat upload already supplies the same SHA-addressed
                # bytes. UI duplicate checks need only the verified original
                # revision; actual consumers still read/hash the full source.
                if isinstance(raw, StagedUpload):
                    _verified_original(profile, existing_source)
                else:
                    from app.monthly_report_source_revision import verified_source_revision
                    verified_source_revision(profile, existing_source)
            except (ValueError, OSError):
                try:
                    if isinstance(raw, StagedUpload):
                        from app.monthly_report_streamed_upload import publish_staged_original
                        publish_staged_original(_path(profile, digest, existing_source.suffix), raw)
                        _verified_original(profile, existing_source)
                    else:
                        library._atomic_write(_path(profile, digest, existing_source.suffix), raw)
                        source_bytes(profile, existing_source)
                except (ValueError, OSError):
                    messages.append(f"Could not restore saved source: {label}. The report still needs a valid copy.")
                    continue
                messages.append(f"Saved source restored: {label}. Prior reviews and report history are unchanged.")
                # Replace the size already counted for a damaged copy. Missing
                # originals contribute zero until their successful restoration.
                sizes += size - counted_sizes.get(digest, 0)
                counted_sizes[digest] = size
            else:
                again = _read_again(profile, sources[digest], raw, digests) if existing_source.id in readable else None
                grown = [len(new) - len(old) for old, new in zip(
                    existing_source.page_texts, again.source.page_texts) if new != old] if again is not None else []
                if grown and text_size + sum(grown) <= MAX_REPORT_TEXT:
                    sources[digest] = again
                    text_size += sum(grown)
                    messages.append(f"Read again: {label}. " + (
                        "1 page that could not be read before now has its text." if len(grown) == 1 else
                        f"{len(grown)} pages that could not be read before now have their text."))
                    if on_checkpoint is not None:
                        on_checkpoint(tuple(sources.values()))
                # Rechecking a parent's already known children is routine and
                # must not create a duplicate warning for every attachment.
                elif not rechecking:
                    messages.append(f"Duplicate skipped: {label}")
            if (existing_source.suffix in ('.eml', '.msg')
                    and (depth == 0 or (rechecking and depth == 1))):
                try:
                    attachments = _retry_email_attachments(raw, existing_source)
                except (ValueError, OSError, LookupError, RuntimeError, UnicodeError):
                    messages.append(f"Not read: {label}. The email's attachments could not be checked; "
                                    "reselect the email or add needed attachments separately.")
                else:
                    queue.extend((name, data, depth + 1, digest, index, True)
                                 for index, (name, data) in enumerate(attachments, 1))
            continue
        if len(sources) >= MAX_SOURCES:
            messages.append(f"Not read: {label}. Report limit is {MAX_SOURCES:,} source files including attachments. Remove unused sources before adding more.")
            continue
        if sizes + size > MAX_REPORT_BYTES:
            messages.append(f"Not read: {label}. Report limit is {byte_limit_label(MAX_REPORT_BYTES)} of source files including attachments. Remove unused sources or use a smaller copy.")
            continue
        suffix = Path(filename).suffix.casefold()
        if suffix not in SUPPORTED:
            messages.append(f"Not read: {label}. Unsupported or nested attachment; retained in the original email.")
            continue
        path = _path(profile, digest, suffix)
        already_present = path.exists()
        cache = _path(profile, digest, ".json")
        existing_cache = cache.exists()
        stage = cache.with_name(digest + ".parse-stage.json")
        existing_stage = stage.exists()
        try:
            if isinstance(raw, StagedUpload):
                content, attachments = ingest(profile, filename, raw, max_new_text=MAX_REPORT_TEXT - text_size,
                                              added=True, _digests=digests)
            else:
                content, attachments = ingest(profile, filename, raw, added=True, _digests=digests)
            added = sum(map(len, content.source.page_texts))
            if text_size + added > MAX_REPORT_TEXT:
                raise ValueError(f"Total extracted text exceeds {MAX_REPORT_TEXT:,} characters. Remove unused sources or split the report.")
        except (ValueError, OSError, LookupError, csv.Error, RuntimeError, BadZipFile,
                zlib.error, fitz.mupdf.FzErrorBase) as exc:
            _discard_rejected(path, cache, digest, already_present, existing_cache,
                              stage=stage, existing_stage=existing_stage)
            if isinstance(exc, OSError):
                reason = "Storage or file reader was unavailable; retry this file."
            elif isinstance(exc, zlib.error):
                reason = "Compressed file data is damaged. Export a fresh copy and upload it again."
            elif isinstance(exc, fitz.mupdf.FzErrorBase):
                reason = "PDF pages could not be decoded. Retry this file or export a fresh PDF copy."
            elif isinstance(exc, (KeyError, IndexError)):
                reason = "The file is missing required document data. Export a fresh copy and upload it again."
            elif isinstance(exc, LookupError):
                reason = "The file uses an unknown text encoding; provide a UTF-8 copy."
            elif isinstance(exc, BadZipFile):
                reason = "The Word or workbook package is damaged. Export a fresh copy and upload it again."
            elif isinstance(exc, RecursionError):
                reason = "The file structure is too deeply nested. Export a simpler copy and upload it again."
            elif isinstance(exc, fitz.FileDataError):
                reason = "The PDF is damaged or is not a valid PDF. Export a fresh copy and upload it again."
            else:
                reason = str(exc)[:300]
            messages.append(f"Not read: {label}. {reason}")
            continue
        except BaseException:
            # An unexpected fault is still raised (never hidden as a file
            # failure), but the upload it rejected must not stay on disk.
            _discard_rejected(path, cache, digest, already_present, existing_cache,
                              stage=stage, existing_stage=existing_stage)
            raise
        if parent_digest:
            content = replace(content, source=replace(
                content.source, attachment_parent_sha256=parent_digest,
                attachment_index=attachment_index))
        sources[digest] = content
        sizes += size
        counted_sizes[digest] = size
        text_size += added
        queue.extend((name, data, depth + 1, digest, index, False)
                     for index, (name, data) in enumerate(attachments, 1))
        if on_checkpoint is not None:
            # A completed parent or direct attachment must remain reachable
            # even if a later item interrupts this batch before it returns.
            on_checkpoint(tuple(sources.values()))
    return tuple(sources.values()), tuple(messages)


# A single page-publication operation may need dozens of pages from the same
# large source. Only one caller/thread owns this context: no cross-session
# Streamlit objects, and nothing here grants report/source approval.
_PAGE_READS = ContextVar("monthly_page_verified_sources", default=None)
MAX_PAGE_READ_CACHE_BYTES = 64 * 1024 * 1024


@contextmanager
def _page_read_scope():
    scope = {"raw": OrderedDict(), "bytes": 0,
             "verified": {}, "docx": None, "large_pdf": {}}
    token = _PAGE_READS.set(scope)
    try:
        yield
        # Even an intact derived raster is never authority for a missing or
        # replaced original. Reverify each *used* source once on publication.
        # One exit check per source replaces N independent page-read hashes;
        # it streams, so a large DOCX is not held in memory just to be hashed.
        for profile, source in scope["verified"].values():
            _stream_verified_original(profile, source)
        for profile, source, path, state in scope["large_pdf"].values():
            _check_pdf_file_binding(profile, source, path, state)
    finally:
        _PAGE_READS.reset(token)


def _page_verified_bytes(profile, source):
    scope = _PAGE_READS.get()
    if scope is None:
        return source_bytes(profile, source)
    key = (profile.contract, profile.key, source.sha256, source.suffix)
    if key in scope["raw"]:
        scope["raw"].move_to_end(key)
        return scope["raw"][key]
    raw = source_bytes(profile, source)
    scope["verified"][key] = (profile, source)
    if len(raw) <= MAX_PAGE_READ_CACHE_BYTES:
        while scope["raw"] and scope["bytes"] + len(raw) > MAX_PAGE_READ_CACHE_BYTES:
            _, evicted = scope["raw"].popitem(last=False)
            scope["bytes"] -= len(evicted)
        scope["raw"][key] = raw
        scope["bytes"] += len(raw)
    return raw


def _pdf_file_state(path):
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _check_pdf_file_binding(profile, source, path, state):
    if (_existing_original_path(profile, source.sha256, source.suffix) != path
            or _pdf_file_state(path) != state):
        raise ValueError("A source file failed its integrity check.")


@contextmanager
def _open_large_pdf(profile, source):
    """Read a large owned original from disk, with bounded integrity checks.

    A page batch hashes its original once before use and again on scope exit;
    each page also checks file identity before and after rasterization. A
    standalone preview performs both hashes before returning its image.
    """
    scope = _PAGE_READS.get()
    key = (profile.contract, profile.key, source.sha256, source.suffix)
    binding = scope["large_pdf"].get(key) if scope is not None else None
    if binding is None:
        path = _existing_original_path(profile, source.sha256, source.suffix)
        state = _pdf_file_state(path)
        _stream_verified_original(profile, source)
        _check_pdf_file_binding(profile, source, path, state)
        binding = (profile, source, path, state)
        if scope is not None:
            scope["large_pdf"][key] = binding
    _, _, path, state = binding
    _check_pdf_file_binding(profile, source, path, state)
    with fitz.open(str(path), filetype="pdf") as pdf:
        yield pdf
    _check_pdf_file_binding(profile, source, path, state)
    if scope is None:
        _stream_verified_original(profile, source)
        _check_pdf_file_binding(profile, source, path, state)


@traced("optional_visual_read")
def page_image(profile: ReportProfile, content: SourceContent, number: int, *, preview: bool = False, _pdf_image=None,
               cover_prices: bool = False):
    """One page as a report picture.

    With `cover_prices`, a PDF page whose text shows prices prints with every
    price covered in the raster (#1780); a page whose prices cannot all be
    placed raises instead of printing them.
    """
    source = content.source
    from app.monthly_report_price_cover import page_has_price
    cover_prices = (cover_prices and not preview and source.suffix == ".pdf"
                    and 1 <= number <= len(source.page_texts)
                    and page_has_price(source.page_texts[number - 1]))
    if cover_prices:
        _pdf_image = None  # a worker's raster is never covered
    active = _PAGE_READS.get()
    if active is not None:
        # Cached assets also require an authenticated original at the end of
        # the current prepare_pages operation, even when no decode is needed.
        key = (profile.contract, profile.key, source.sha256, source.suffix)
        active["verified"][key] = (profile, source)
    if number < 1 or number > len(source.page_texts):
        raise ValueError("Source page does not exist.")
    directory = _path(profile, source.sha256, source.suffix).parent / "prepared" / source.sha256
    # Older DOCX previews were incorrectly prepared at print resolution.
    # Keep those assets intact and give the corrected derivative its own key.
    purpose = ("preview-docx-v2" if preview and source.suffix == ".docx" else "preview" if preview
               else COVERED_PURPOSE if cover_prices else PRINT_CACHE_PURPOSE)
    cache = directory / f"{number}-{purpose}.json"
    if cache.exists():
        # Disposable page rasters can be lost or damaged independently of the
        # retained source. A bad *cache* is never authority to reject the source:
        # rederive it below, after the original's normal integrity checks.
        # Bound the actual read too; stat-before-read cannot cap a replacement.
        try:
            saved = library._read(cache)
            if not isinstance(saved, dict):
                raise ValueError("Invalid prepared image metadata.")
            ref, extension = saved.get("asset"), saved.get("extension")
            if (not isinstance(ref, str)
                    or not re.fullmatch(r"[0-9a-f]{64}\.(?:jpg|png)", ref)
                    or extension not in ("jpg", "png") or not ref.endswith("." + extension)
                    or any(type(saved.get(field)) is not int or saved[field] <= 0
                           for field in ("width", "height"))):
                raise ValueError("Invalid prepared image metadata.")
            with (directory / ref).open("rb") as stream:
                data = stream.read(MAX_CACHED_PAGE_IMAGE_BYTES + 1)
            if (len(data) > MAX_CACHED_PAGE_IMAGE_BYTES
                    or library.asset_reference(data, extension) != ref):
                raise ValueError("A prepared source image failed its integrity check.")
        except (OSError, ValueError, KeyError, TypeError):
            # Do not delete a bad cache or touch a report. The authenticated
            # source is decoded and an atomic fresh derivative is published
            # only after it has been prepared successfully.
            pass
        else:
            # A standalone cached PDF preview has no page-batch exit check.
            # The derivative is not authority for a missing or changed source.
            if source.suffix == ".pdf" and active is None:
                _stream_verified_original(profile, source)
            return ReportImage(data, extension, saved["width"], saved["height"])
    large_pdf = (source.suffix == ".pdf" and _pdf_image is None
                 and _existing_original_path(profile, source.sha256, source.suffix).stat().st_size
                 > MAX_PAGE_READ_CACHE_BYTES)
    raw = (_page_verified_bytes(profile, source)
           if source.suffix != ".docx" and _pdf_image is None and not large_pdf else b"")
    if source.suffix == ".pdf":
        if _pdf_image is not None:
            # Only the internal verified process-worker path supplies this.
            result = _pdf_image
        else:
            pdf_input = (_open_large_pdf(profile, source) if large_pdf
                         else fitz.open(stream=raw, filetype="pdf"))
            with pdf_input as pdf:
                page = pdf[number-1]
                if preview:
                    dpi = 96
                    width, height = page.rect.width * dpi / 72, page.rect.height * dpi / 72
                    if width <= 0 or height <= 0 or width * height > ocr._MAX_PIXELS_PER_FRAME:
                        raise ValueError("This PDF page is too large to rasterize safely.")
                    with span("raster"):
                        png = page.get_pixmap(dpi=dpi, alpha=False).tobytes("png")
                    result = normalize_report_image(png, ".png", line_art=True, dpi=dpi)
                else:
                    boxes = ()
                    if cover_prices:
                        from app.monthly_report_price_cover import cover_boxes
                        text = source.page_texts[number - 1]
                        lines = tuple((text[start:end], box) for page_number, start, end, _, box
                                      in content.ocr_spans if page_number == number)
                        boxes = cover_boxes(page, text, lines)
                        if boxes is None:
                            raise ValueError(PRICES_NOT_COVERED.format(number=number, filename=source.filename))
                    with span("raster"):
                        result = print_page_image(page, max_pixels=ocr._MAX_PIXELS_PER_FRAME, cover=boxes)
    elif source.suffix in ocr.SUPPORTED_IMAGE_SUFFIXES:
        # A multi-frame original can be named .jpg/.jpeg. Preserve that source
        # suffix and hash, but address the verified MPO frame by its item index.
        mpo = (source.suffix == ".mpo" or
               "MPO pictures are separate source pages in their original order; review each picture before inclusion." in source.notices)
        result = normalize_report_image(raw, ".mpo" if mpo else source.suffix, dpi=96 if preview else 200,
                                        contract=profile.contract, key=profile.key,
                                        **({"frame_index": number - 1} if mpo else {}))
    elif source.suffix == ".docx":
        item_id = dict(content.image_items).get(number)
        if not item_id:
            raise ValueError("This DOCX item has no raster image. Use its extracted text/table instead.")
        path = _path(profile, source.sha256, source.suffix)
        active = _PAGE_READS.get()
        key = (profile.contract, profile.key, source.sha256, source.suffix)
        prior = active["docx"] if active is not None else None
        if prior is not None and prior[0] == key:
            inspected = prior[1]  # Explicit final verification covers this inventory.
        else:
            inspected = inspect_docx(path)
            if active is not None:
                active["verified"][key] = (profile, source)
                active["docx"] = (key, inspected)
        if inspected.sha256 != source.sha256:
            raise ValueError("A source file failed its integrity check.")
        item = next(i for i in inspected.items if i.id == item_id)
        result = read_import_image(path, item, preview=preview)
    else:
        raise ValueError("This source contains text/tables rather than image pages.")
    ref = library.asset_reference(result.data, result.extension)
    library._atomic_write(directory / ref, result.data)
    library._atomic_write(cache, library._store_json_bytes({"schema": 1, "asset": ref, "extension": result.extension,
                                              "width": result.width, "height": result.height}))
    return result


# v2: every amount must be covered, and a sign's amount in the next cell (#1780).
# v3: whole price columns, unit columns, price tables whose cells come apart.
# Pictures made under an older rule are made again, never reused.
COVERED_PURPOSE = PRINT_CACHE_PURPOSE + "-prices-covered-v3"


def covered_page_asset(profile: ReportProfile, source: ReportSource, number: int) -> str | None:
    """The picture that page_image made of this page with its prices covered."""
    try:
        directory = _path(profile, source.sha256, source.suffix).parent / "prepared" / source.sha256
        saved = library._read(directory / f"{number}-{COVERED_PURPOSE}.json")
    except Exception:  # a missing or damaged record proves nothing was covered
        return None
    reference = saved.get("asset") if isinstance(saved, dict) else None
    return reference if isinstance(reference, str) else None


def _covered_record(profile, source, number):
    directory = _path(profile, source.sha256, source.suffix).parent / "prepared" / source.sha256
    return directory / f"{number}-{COVERED_PURPOSE}.json"


def covered_page_assets(profile: ReportProfile, source: ReportSource, number: int) -> frozenset:
    """Every picture of this page with its prices covered: the one made, and
    any smaller copy of it re-encoded to fit the report's picture allowance."""
    first = covered_page_asset(profile, source, number)
    if first is None:
        return frozenset()
    record = _covered_record(profile, source, number)
    smaller = set()
    # One small file per smaller copy, so two sessions never overwrite each other.
    for path in record.parent.glob(f"{number}-{COVERED_PURPOSE}-smaller-*.json"):
        try:
            saved = library._read(path)
        except Exception:  # noqa: BLE001 - a damaged record proves nothing
            continue
        if isinstance(saved, dict) and saved.get("covers") == first and isinstance(saved.get("asset"), str):
            smaller.add(saved["asset"])
    return frozenset({first, *smaller})


def _remember_smaller_cover(profile, source, number, original, smaller):
    """A covered picture re-encoded smaller keeps its covering: the boxes are in the pixels."""
    if covered_page_asset(profile, source, number) != original:
        return
    record = _covered_record(profile, source, number)
    name = re.sub(r"[^A-Za-z0-9._-]", "_", smaller)
    library._atomic_write(record.parent / f"{number}-{COVERED_PURPOSE}-smaller-{name}.json",
                          library._store_json_bytes({"schema": 1, "covers": original, "asset": smaller}))


def prices_can_be_covered(profile: ReportProfile, content: SourceContent, number: int, destination: str) -> bool:
    """Whether this page can print in `destination`: no price, kept prices, or all covered."""
    from app.monthly_report_price_cover import cover_boxes, needs_cover
    source = content.source
    if not needs_cover(source, number, destination):
        return True
    if source.suffix != ".pdf":
        return False
    text = source.page_texts[number - 1]
    lines = tuple((text[start:end], box) for page_number, start, end, _, box
                  in content.ocr_spans if page_number == number)
    try:
        with fitz.open(stream=_page_verified_bytes(profile, source), filetype="pdf") as pdf:
            return cover_boxes(pdf[number - 1], text, lines) is not None
    except (OSError, ValueError, RuntimeError):
        return False


PRICES_NOT_COVERED = ("Page {number} of {filename} shows prices that could not all be found on the page "
                      "to cover, so it was left out.")


def source_reference(source: ReportSource, number: int) -> str:
    return f"{source.id}:{number}:{source.fingerprint}"


def image_numbers(content: SourceContent) -> tuple[int, ...]:
    if content.source.suffix == ".docx":
        return tuple(n for n, _ in content.image_items)
    if content.source.suffix == ".pdf" or content.source.suffix in ocr.SUPPORTED_IMAGE_SUFFIXES:
        return tuple(range(1, len(content.source.page_texts) + 1))
    return ()



def _prepared_page_images(profile, planned):
    """Keep the canonical page order and content-addressed cache writer in parent.

    The process path is exclusive to a *large*, uncached, single-PDF range.
    Never move two-page PreviewStore paints, source identity or human review
    policy into a worker. Do not hold a cache or report-library lock in children.
    """
    from app.monthly_report_parallel_pages import MIN_PDF_BYTES, RASTER_SLOT, eligible, parallel_pages

    from app.monthly_report_price_cover import covers_prices, page_has_price

    from app.monthly_report_mbcx_financial_pages import has_financial_page_review

    def cover(content, slot, number):
        # A reviewed MBCx financial page prints its reviewed amounts.
        return (covers_prices(slot) and page_has_price(content.source.page_texts[number - 1])
                and not has_financial_page_review(content.source, number))

    for _, records in groupby(planned, key=lambda item: item[0].source.id):
        items = tuple(records)
        content = items[0][0]
        source = content.source
        if source.suffix == ".pdf" and not any(cover(*item) for item in items):
            path = _existing_original_path(profile, source.sha256, source.suffix)
            prepared = _path(profile, source.sha256, source.suffix).parent / "prepared" / source.sha256
            cold = sum(not (prepared / f"{number}-{PRINT_CACHE_PURPOSE}.json").is_file()
                       for _, _, number in items)
            if (path.stat().st_size >= MIN_PDF_BYTES and eligible(cold)
                    and RASTER_SLOT.acquire(blocking=False)):
                try:
                    # Authenticate the exact original before dispatch; each
                    # process revalidates it before opening its own PDF.
                    _stream_verified_original(profile, source)
                    rasters = parallel_pages(
                        path, source.sha256, (number for _, _, number in items),
                        dpi=PRINT_PAGE_DPI, max_pixels=ocr._MAX_PIXELS_PER_FRAME,
                        max_source_bytes=file_size_limit(source.suffix))
                    with closing(rasters):
                        for (record_content, slot, number), (returned, image) in zip(
                                items, rasters, strict=True):
                            if returned != number:
                                raise ValueError("Prepared PDF page order changed.")
                            yield record_content, slot, number, page_image(
                                profile, record_content, number, _pdf_image=image)
                finally:
                    RASTER_SLOT.release()
                continue
        for record_content, slot, number in items:
            yield record_content, slot, number, page_image(
                profile, record_content, number, cover_prices=cover(record_content, slot, number))


def _visually_blank_pdf_raster(normalized):
    """Ignore invisible PDF text: a nearly white raster cannot be report evidence."""
    from app.image_open import open_image
    with open_image(BytesIO(normalized.data), formats=("JPEG", "PNG")) as image:
        # This is the actual print raster, not OCR, text counts, or file size.
        # Use a conservative threshold: even one genuinely dark pixel keeps
        # a sparse marked page eligible. Fully transparent pixels show white.
        if "A" in image.getbands():
            from PIL import Image
            opaque = Image.new("RGBA", image.size, "white")
            opaque.alpha_composite(image.convert("RGBA"))
            extrema = opaque.convert("RGB").getextrema()
        elif image.mode == "L":
            return image.getextrema()[0] >= 248
        else:
            extrema = (image if image.mode == "RGB" else image.convert("RGB")).getextrema()
        return all(darkest >= 248 for darkest, _ in extrema)


def prepare_pages(profile: ReportProfile, contents: tuple[SourceContent, ...],
                  destinations: tuple[tuple[str, str], ...], *,
                  only_pages: frozenset[tuple[str, int]] | None = None,
                  remaining_image_bytes: int | None = None,
                  blank_references: list[tuple[str, int]] | None = None,
                  period: ReportPeriod | None = None) -> tuple[ResolvedBlock, ...]:
    """Prepare into content-addressed storage, with an aggregate limit.

    An optional subset restricts which pages are actually inserted without
    changing the canonical source fingerprint used in provenance references.
    No shared profile defaults, manifest, or snapshot is changed here.
    A deliberately reviewed source page that proves blank in print remains
    available in the original and never produces a caption-only occurrence.
    The optional collector receives those exact source/page IDs on success.
    """
    from app.monthly_report_content_policy import page_allowed, page_include_overridden
    sources = {c.source.id: c for c in contents}
    # Legacy (source, section) routes still embed all selected pages. The
    # per-page route adds an explicit page number, so mixed original PDFs can
    # contribute *different* reviewed pages without cloning any page.
    arities = {len(entry) for entry in destinations}
    if arities not in ({2}, {3}, set()):
        raise ValueError("Choose one consistent source/page routing format.")
    if arities == {2} and len(dict(destinations)) != len(destinations):
        raise ValueError("Each source needs one page destination.")
    if arities == {3} and len({(identity, number) for identity, _, number in destinations}) != len(destinations):
        raise ValueError("Each source page may be routed only once; duplicate page destination.")
    allowed_pairs = set(only_pages) if only_pages is not None else None
    matched_pairs = set()
    planned = []
    if arities == {3}:
        for identity, slot, number in destinations:
            if identity not in sources or slot not in PAGE_DESTINATIONS:
                raise ValueError("Unknown page source or destination.")
            content = sources[identity]
            if (type(number) is not int or number not in image_numbers(content)
                    or number not in content.source.selected_pages):
                raise ValueError("Selected source page does not exist or is no longer selected.")
            if allowed_pairs is None or (identity, number) in allowed_pairs:
                matched_pairs.add((identity, number))
                planned.append((content, slot, number))
    else:
        for identity, slot in destinations:
            if identity not in sources or slot not in PAGE_DESTINATIONS:
                raise ValueError("Unknown page source or destination.")
            content = sources[identity]
            allowed = set(image_numbers(content))
            selected = tuple(
                n for n in content.source.selected_pages
                if n in allowed and (allowed_pairs is None or (identity, n) in allowed_pairs))
            matched_pairs.update((identity, n) for n in selected)
            if any(n < 1 or n > len(content.source.page_texts) for n in content.source.selected_pages):
                raise ValueError("Selected source page does not exist.")
            planned.extend((content, slot, n) for n in selected)
    if allowed_pairs is not None and matched_pairs != allowed_pairs:
        raise ValueError("The requested source pages changed. Review them again before inclusion.")
    if len(planned) > MAX_EMBED_PAGES:
        raise ValueError("Embedding limit is 150 selected image/PDF pages per report. Reduce the selection before preparing.")
    for content, slot, number in planned:
        from app.monthly_report_source_details import page_service_period_conflict
        if page_service_period_conflict(content.source.page_texts[number - 1], period, slot):
            raise ValueError(f"Page {number} of {content.source.filename} contains a service date outside the reporting month. Leave the page out or use a separately reviewed in-month item.")
        if not page_allowed(content.source, number, profile=profile, destination=slot):
            raise ValueError(f"Check page {number} of {content.source.filename} before including it. Prices, legal-only, blank/signature-only and wrong-site pages cannot be included.")
    budget = MAX_PREPARED_IMAGES_BYTES if remaining_image_bytes is None else min(
        MAX_PREPARED_IMAGES_BYTES, max(0, remaining_image_bytes))

    def over_budget(source, number):
        return ValueError(f"Adding page {number} of {source.filename} would exceed the "
                          f"{MAX_PREPARED_IMAGES_MB} MB limit for report images. "
                          "Remove pages and try again. No pages were added.")

    if planned and not budget:
        first, _, number = planned[0]
        raise over_budget(first.source, number)
    grouped, total, staged, retained_only = {}, 0, {}, []
    # Publish only after the complete batch fits and the read scope has
    # reverified its inputs. Stage on disk rather than retaining the whole
    # image allowance in memory. Disposable derivative caches are unchanged.
    with tempfile.TemporaryDirectory(prefix="monthly-prepared-pages-") as staging:
        # Explicit closing propagates aborted/stale requests into worker teardown.
        # The read scope closes last: each used original is reverified on exit.
        with _page_read_scope(), closing(_prepared_page_images(profile, planned)) as prepared:
            for content, slot, number, normalized in prepared:
                if content.source.suffix == ".pdf" and _visually_blank_pdf_raster(normalized):
                    if page_include_overridden(content.source, number):
                        retained_only.append((content.source.id, number))
                        continue
                    raise ValueError(f"Page {number} of {content.source.filename} is visually blank and was not added. Exclude that page or upload the complete source.")
                if total + len(normalized.data) > budget:
                    from app.monthly_report_image_shrink import shrink_image_bytes
                    smaller = shrink_image_bytes(normalized.data, budget - total)
                    if smaller is not None and len(smaller[0]) < len(normalized.data):
                        original = library.asset_reference(normalized.data, normalized.extension)
                        normalized = replace(normalized, data=smaller[0], extension=smaller[1],
                                             width=smaller[2], height=smaller[3])
                        _remember_smaller_cover(profile, content.source, number, original,
                                                library.asset_reference(normalized.data, normalized.extension))
                total += len(normalized.data)
                if total > budget:
                    raise over_budget(content.source, number)
                ref = library.asset_reference(normalized.data, normalized.extension)
                if ref not in staged:
                    path = Path(staging) / ref
                    path.write_bytes(normalized.data)
                    staged[ref] = path
                caption = dict(content.source.captions).get(number, f"{content.source.filename} · page/item {number}")
                grouped.setdefault(slot, []).append((ref, caption, source_reference(content.source, number)))
        asset_dir = library._profile_path(profile.contract, profile.key) / "assets"
        from app.monthly_report_objects import store_file
        for ref, path in staged.items():
            destination = asset_dir / ref
            library._qa_path_guard(destination)
            store_file(destination, path)
    from app.monthly_report_asset_instances import new_asset_instance, with_asset_instances
    blocks = tuple(with_asset_instances(ResolvedBlock(slot, "This month", asset_hashes=tuple(v[0] for v in values),
                               asset_captions=tuple(v[1] for v in values), references=tuple(v[2] for v in values),
                               ), tuple(new_asset_instance(v[0], (v[2],), source_caption=v[1]) for v in values))
                 for slot, values in grouped.items())
    from app.monthly_report_asset_review import approve_all_assets, refresh_asset_source_context
    reviewed = tuple(approve_all_assets(refresh_asset_source_context(b, tuple(c.source for c in contents))) for b in blocks)
    if blank_references is not None:
        blank_references.extend(retained_only)
    return reviewed
