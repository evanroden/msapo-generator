"""Confirmed contract/site directories, separate from report membership.

XLSX is read as bounded, sparse XML: no macros, formulas, links or objects run.
Only reviewed records become runtime data. Each contract has an atomic head and
restorable history; directory updates never mutate profiles or report snapshots.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from collections import Counter, OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from io import BytesIO
import hashlib
import math
import re
import zlib
from zipfile import BadZipFile, ZipFile
from xml.parsers import expat

from defusedxml import ElementTree as ET
from defusedxml.common import DefusedXmlException

from app import monthly_report_library as library
from app.monthly_report_import import _resolve
from app.monthly_report_model import BlockSpec, ColumnSpec, Facility, ReportProfile, ResolvedBlock

from app.monthly_report_size_limits import limit_bytes as _limit_bytes
MAX_UPLOAD_BYTES = _limit_bytes("MSAPO_MAX_DIRECTORY_UPLOAD_MB", 30)
MAX_EXPANDED_BYTES = _limit_bytes("MSAPO_MAX_DIRECTORY_EXPANDED_MB", 80)
MAX_PART_BYTES = _limit_bytes("MSAPO_MAX_DIRECTORY_PART_MB", 16)
MAX_CELLS = 100_000
MAX_TEXT = 4_000_000
MAX_SITES = 500
MAX_CONTACTS = 50
MAX_CONTACT_SOURCE_TEXT = 1000
MAX_XML_ELEMENTS = 750_000
MAX_XML_TEXT = 8_000_000
MAX_XML_DEPTH = 64
MAX_XML_NAMES = 512
MAX_XML_NAME_BYTES = 128 * 1024
MAX_XML_NAMESPACE_BYTES = 4096
MAX_XML_TOKEN_BYTES = 128 * 1024
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


@dataclass(frozen=True)
class DirectoryCell:
    row: int
    column: int
    value: str
    formula: bool = False
    number_format: str = ""


@dataclass(frozen=True)
class DirectorySheet:
    name: str
    cells: tuple[DirectoryCell, ...]
    hidden: bool = False

    @property
    def summary(self):
        name = re.sub(r"^\d+\s*[-.]\s*", "", self.name).strip().casefold()
        return name in ("index", "contents", "totals", "summary", "active contracts", "contracts")

    def values(self):
        return {(c.row, c.column): c.value for c in self.cells}


@dataclass(frozen=True)
class DirectoryWorkbook:
    sha256: str
    sheets: tuple[DirectorySheet, ...]
    notices: tuple[str, ...]
    date1904: bool = False


@dataclass
class _BatchReads:
    raw: bytes
    workbook: DirectoryWorkbook | None = None
    records: OrderedDict = field(default_factory=OrderedDict)
    record_bytes: int = 0


_BATCH_READS = ContextVar("directory_batch_reads", default=None)
_BATCH_RECORD_LIMIT = 128
_BATCH_RECORD_BYTES = 8 * 1024 * 1024


@contextmanager
def _batch_reads(raw):
    """Reuse validation/discovery only within one synchronous batch save.

    No global/session cache or caller-supplied 'validated' flag. Current heads,
    locked revision checks and durable readback still use fresh storage reads.
    """
    token = _BATCH_READS.set(_BatchReads(raw))
    try:
        yield
    finally:
        _BATCH_READS.reset(token)


@contextmanager
def preloaded_directory_reads():
    """Reuse directory reads within one synchronous render (owner, #1529).

    A navigation rerun asks for the same directory many times; reading and
    validating it once per render keeps page changes fast without a spinner.
    Reuse is keyed by each file's stat fingerprint, so a write during the
    render is seen on the next read. Saves still compare with a fresh read.
    Nothing survives the render.
    """
    if _BATCH_READS.get() is not None:
        yield
        return
    token = _BATCH_READS.set(_BatchReads(raw=b""))
    try:
        yield
    finally:
        _BATCH_READS.reset(token)


def _inspect_import(raw):
    batch = _BATCH_READS.get()
    # Only immutable bytes from this exact invocation share validation.
    if batch is None or not isinstance(raw, bytes) or raw is not batch.raw:
        return inspect_workbook(raw)
    if batch.workbook is None:
        batch.workbook = inspect_workbook(raw)
    return batch.workbook


def _discovery_state(path):
    batch = _BATCH_READS.get()
    if batch is None:
        return _state(library._read(path))
    library._qa_path_guard(path)  # Never let reuse cross a namespace reset.
    try:
        stat = path.stat()
    except OSError as exc:
        raise library.LibraryError("Saved report data could not be read; existing data was preserved.") from exc
    fingerprint = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    cached = batch.records.pop(path, None)
    if cached is not None:
        batch.record_bytes -= cached[0][2]
    state = cached[1] if cached is not None and cached[0] == fingerprint else _state(library._read(path))
    if stat.st_size <= _BATCH_RECORD_BYTES:
        batch.records[path] = (fingerprint, state)
        batch.record_bytes += stat.st_size
        while len(batch.records) > _BATCH_RECORD_LIMIT or batch.record_bytes > _BATCH_RECORD_BYTES:
            _, evicted = batch.records.popitem(last=False)
            batch.record_bytes -= evicted[0][2]
    return state


@dataclass(frozen=True)
class DirectoryContact:
    role: str
    name: str = ""
    phone: str = ""
    email: str = ""
    source: str = ""


@dataclass(frozen=True)
class DirectorySite:
    key: str
    title: str
    aliases: tuple[str, ...] = ()
    address: str = ""
    contacts: tuple[DirectoryContact, ...] = ()
    source: str = ""
    active: bool = True

    @property
    def facility(self):
        return Facility(self.key, self.title, self.aliases)


@dataclass(frozen=True)
class DirectoryState:
    contract: str
    revision: int
    sites: tuple[DirectorySite, ...]
    actor: str
    updated_at: str
    source_sha256: str = ""
    source_sheet: str = ""
    action: str = "save"
    archived: bool = False
    contract_contacts: tuple[DirectoryContact, ...] = ()


def _coord(address):
    match = re.fullmatch(r"([A-Z]{1,3})([1-9]\d{0,6})", address or "")
    if not match:
        raise ValueError("Invalid workbook cell address.")
    column = 0
    for letter in match[1]:
        column = column * 26 + ord(letter) - 64
    if column > 16384 or int(match[2]) > 1048576:
        raise ValueError("Workbook cell is outside Excel's bounds.")
    return int(match[2]), column


def column_name(column):
    result = ""
    while column:
        column, rem = divmod(column - 1, 26)
        result = chr(65 + rem) + result
    return result


@dataclass
class _XmlBudget:
    elements: int = 0
    text: int = 0
    names: set[str] = field(default_factory=set)
    name_bytes: int = 0


def _guard_xml_names(archive, part):
    """Validate raw names before Expat can expand namespace-qualified attributes.

    Namespace callbacks happen after native expansion. A first streaming pass
    with namespace processing disabled avoids that allocation; the existing
    namespace-aware parser then reads only bounded declarations and start tags.
    """
    parser = expat.ParserCreate()
    names, name_bytes, depth = set(), 0, 0

    def forbidden(*args):
        raise ValueError("Workbook XML contains a forbidden DTD or entity.")

    def start(tag, attrs):
        nonlocal name_bytes, depth
        depth += 1
        if depth > MAX_XML_DEPTH or len(attrs) > 64:
            raise ValueError("Workbook XML exceeds the safe parsing budget.")
        for name in (tag, *attrs):
            if name not in names:
                name_bytes += len(name.encode("utf-8"))
                if len(names) >= MAX_XML_NAMES or name_bytes > MAX_XML_NAME_BYTES:
                    raise ValueError("Workbook XML names exceed the safe parsing budget.")
                names.add(name)
        for name, uri in attrs.items():
            if name == "xmlns" or name.startswith("xmlns:"):
                if len(uri) > MAX_XML_NAMESPACE_BYTES or len(uri.encode("utf-8")) > MAX_XML_NAMESPACE_BYTES:
                    raise ValueError("Workbook XML names exceed the safe parsing budget.")

    def end(tag):
        nonlocal depth
        depth -= 1

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.StartDoctypeDeclHandler = forbidden
    parser.EntityDeclHandler = forbidden
    parser.ExternalEntityRefHandler = forbidden
    fed = 0
    try:
        with archive.open(part) as stream:
            while chunk := stream.read(16 * 1024):
                # CurrentByteIndex stops at an unfinished token. Enforce its
                # bound before the next feed could finish a huge attribute map.
                if fed - parser.CurrentByteIndex + len(chunk) > MAX_XML_TOKEN_BYTES:
                    raise ValueError("Workbook XML token exceeds the safe parsing budget.")
                parser.Parse(chunk, False)
                fed += len(chunk)
            parser.Parse(b"", True)
    except expat.ExpatError as exc:
        raise ValueError("Choose a valid XLSX workbook.") from exc


def _stream_xml(archive, part, budget, consume):
    """Read events without building a tree, including unknown/ignored XML.

    Clearing only cells leaves all other elements attached to the root. A SAX
    target allocates no Element objects; budgets also cover metadata, rich text,
    attributes and unexpected elements rather than only recognized cell values.
    ElementTree also caches expanded element/attribute names without a tree, so
    bound that vocabulary across every workbook part before retaining more names.
    """
    _guard_xml_names(archive, part)

    class Target:
        def __init__(self):
            self.path = []

        def _name(self, name):
            if name not in budget.names:
                if len(name) > MAX_XML_NAME_BYTES:
                    raise ValueError("Workbook XML names exceed the safe parsing budget.")
                name_bytes = len(name.encode("utf-8"))
                if (len(budget.names) >= MAX_XML_NAMES
                        or budget.name_bytes + name_bytes > MAX_XML_NAME_BYTES):
                    raise ValueError("Workbook XML names exceed the safe parsing budget.")
                budget.names.add(name)
                budget.name_bytes += name_bytes

        def start_ns(self, prefix, uri):
            # Expat expands a URI into every qualified attribute before start().
            # Reject oversized declarations first, before that amplification.
            if len(uri) > MAX_XML_NAMESPACE_BYTES or len(uri.encode("utf-8")) > MAX_XML_NAMESPACE_BYTES:
                raise ValueError("Workbook XML names exceed the safe parsing budget.")
            self._name(prefix)
            self._name(uri)

        def start(self, tag, attrs):
            budget.elements += 1
            if budget.elements > MAX_XML_ELEMENTS or len(self.path) >= MAX_XML_DEPTH or len(attrs) > 64:
                raise ValueError("Workbook XML exceeds the safe parsing budget.")
            for name in (tag, *attrs):
                self._name(name)
            self._text(sum(len(k) + len(v) for k, v in attrs.items()))
            self.path.append(tag)
            consume("start", tuple(self.path), attrs)

        def end(self, tag):
            consume("end", tuple(self.path), None)
            self.path.pop()

        def _text(self, size):
            budget.text += size
            if budget.text > MAX_XML_TEXT:
                raise ValueError("Workbook XML text exceeds the safe parsing budget.")

        def data(self, value):
            self._text(len(value))
            consume("text", tuple(self.path), value)

        def close(self):
            return None

    parser = ET.XMLParser(target=Target(), forbid_dtd=True)
    with archive.open(part) as stream:
        while chunk := stream.read(16 * 1024):
            parser.feed(chunk)
        parser.close()


def _workbook_metadata(archive, names, budget):
    relations, sheets = {}, []
    rel_tag = "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"

    def relationship(event, path, value):
        if event == "start" and len(path) == 2 and path[-1] == rel_tag:
            identity = value.get("Id", "")
            if identity in relations:
                raise ValueError("Duplicate workbook relationship identity.")
            if len(relations) >= 2000:
                raise ValueError("Workbook relationships exceed the safe parsing budget.")
            target = "" if value.get("TargetMode", "").casefold() == "external" else _resolve("xl/workbook.xml", value.get("Target", ""))
            relations[identity] = target, value.get("Type", "")

    date1904 = False

    def worksheet(event, path, value):
        nonlocal date1904
        if event == "start" and path == (S + "workbook", S + "sheets", S + "sheet"):
            if len(sheets) >= 50:
                raise ValueError("Directory exceeds 50 worksheets; split it before importing.")
            sheets.append(dict(value))
        elif event == "start" and path == (S + "workbook", S + "workbookPr"):
            date1904 = value.get("date1904", "").casefold() in ("1", "true")

    if "xl/_rels/workbook.xml.rels" in names:
        _stream_xml(archive, "xl/_rels/workbook.xml.rels", budget, relationship)
    _stream_xml(archive, "xl/workbook.xml", budget, worksheet)
    return relations, sheets, date1904


# Built-in number formats that change how a stored number reads. Built-in 14
# is the reader's locale short date; it is shown as an ISO date.
_BUILTIN_FORMATS = {1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 9: "0%", 10: "0.00%",
                    14: "yyyy-mm-dd", 15: "d-mmm-yy", 16: "d-mmm", 17: "mmm-yy", 18: "h:mm AM/PM",
                    19: "h:mm:ss AM/PM", 20: "h:mm", 21: "h:mm:ss", 22: "m/d/yy h:mm",
                    37: "#,##0 ;(#,##0)", 38: "#,##0 ;[Red](#,##0)", 39: "#,##0.00;(#,##0.00)",
                    40: "#,##0.00;[Red](#,##0.00)", 45: "mm:ss", 46: "[h]:mm:ss", 47: "mmss.0", 49: "@"}


def _cell_formats(archive, names):
    """Number-format codes by cell style index; styles never block reading values.

    Read under their own budget: an unreadable or oversized styles part leaves
    every cell with its stored value, as before formats were read.
    """
    if "xl/styles.xml" not in names:
        return ()
    custom, styles = {}, []

    def style(event, path, value):
        if event != "start":
            return
        if path == (S + "styleSheet", S + "numFmts", S + "numFmt") and len(custom) < 1000:
            custom[value.get("numFmtId", "")] = value.get("formatCode", "")[:255]
        elif path == (S + "styleSheet", S + "cellXfs", S + "xf"):
            if len(styles) >= 65536:
                raise ValueError("Workbook styles exceed the review budget.")
            styles.append(value.get("numFmtId", "0"))

    try:
        _stream_xml(archive, "xl/styles.xml", _XmlBudget(), style)
    except (ValueError, KeyError, ET.ParseError, DefusedXmlException):
        return ()
    return tuple(custom.get(number) or _BUILTIN_FORMATS.get(int(number), "")
                 if number.isdigit() and len(number) <= 10 else ""
                 for number in styles)


def _format_sections(code):
    """Positive; negative; zero; text sections, splitting only outside quoted text."""
    sections, current, quoted, escaped = [], [], False, False
    for char in code:
        if escaped:
            current.append(char)
            escaped = False
            continue
        if char in "\\_*" and not quoted:
            current.append(char)
            escaped = True
            continue
        quoted ^= char == '"'
        if char == ";" and not quoted:
            sections.append("".join(current))
            current = []
        else:
            current.append(char)
    return [*sections, "".join(current)]


def _format_parts(section):
    """Literal text and pattern characters of one format section, or None if unsupported."""
    parts, index = [], 0
    while index < len(section):
        char = section[index]
        if char == '"':
            end = section.find('"', index + 1)
            if end < 0:
                return None
            parts.append(("text", section[index + 1:end]))
            index = end + 1
        elif char == "\\" and index + 1 < len(section):
            parts.append(("text", section[index + 1]))
            index += 2
        elif char in "_*" and index + 1 < len(section):
            parts.append(("text", " " if char == "_" else ""))
            index += 2
        elif char == "[":
            end = section.find("]", index)
            # Currency tags carry visible text; colours and locale codes do
            # not. Conditions and elapsed time keep the stored value.
            if end < 0:
                return None
            tag = section[index + 1:end]
            currency = re.fullmatch(r"\$([^-]*)(?:-[0-9a-fA-F]+)?", tag)
            if currency:
                parts.append(("text", currency[1]))
            elif not re.fullmatch(r"(?i)red|black|blue|green|white|yellow|magenta|cyan|color\s*\d+", tag):
                return None
            index = end + 1
        elif section[index:index + 7].casefold() == "general":
            parts.append(("general", ""))
            index += 7
        elif section[index:index + 5].upper() == "AM/PM" or section[index:index + 3].upper() == "A/P":
            parts.append(("date", "p"))
            index += 5 if section[index:index + 5].upper() == "AM/PM" else 3
        elif char in "0#?.,%":
            parts.append(("number", char))
            index += 1
        elif char.casefold() in "ymdhs":
            parts.append(("date", char.casefold()))
            index += 1
        elif char.casefold() in "e@" or char in "\\_*":
            return None  # scientific and text formats
        else:
            parts.append(("text", char))
            index += 1
    if any(kind == "number" for kind, _ in parts) and ("text", "/") in parts:
        return None  # fractions
    return parts


def formatted_value(cell, *, date1904=False):
    """A numeric cell as its saved number format shows it.

    Grouping, decimals, percentages and literal units are applied; dates and
    times are shown in ISO form. Unsupported or ambiguous formats, text and
    formulas without a stored value keep the stored value unchanged.
    """
    code = cell.number_format
    try:
        number = float(cell.value)
    except ValueError:
        return cell.value
    if not math.isfinite(number):
        return cell.value
    sections = _format_sections(code)
    # Negative and zero sections may use their own text; keep those values.
    if not code or (number < 0 and len(sections) > 1) or (number == 0 and len(sections) > 2):
        return cell.value
    parts = _format_parts(sections[0])
    if not parts:
        return cell.value
    kinds = {kind for kind, _ in parts}
    letters = {value for kind, value in parts if kind == "date"}
    if "date" in kinds:
        # Commas and periods are ordinary long-date separators, not a
        # numeric placeholder. Actual numeric patterns (including fractional
        # seconds) remain unsupported rather than silently losing precision.
        numeric_pattern = any(kind == "number" and value not in {",", "."}
                              for kind, value in parts)
        if numeric_pattern or number < 0 or number > 2958465:
            return cell.value
        base = datetime(1904, 1, 1) if date1904 else datetime(1899, 12, 31 if number < 60 else 30)
        try:
            moment = base + timedelta(seconds=round(number * 86400))
        except OverflowError:
            return cell.value
        has_date = bool(letters & {"y", "d"}) or ("m" in letters and not letters & {"h", "s", "p"})
        has_time = bool(letters & {"h", "s", "p"})
        time = moment.strftime("%H:%M:%S" if "s" in letters else "%H:%M")
        if has_date and has_time:
            return moment.strftime("%Y-%m-%d") + " " + time
        return moment.strftime("%Y-%m-%d") if has_date else time
    pattern = "".join(value for kind, value in parts if kind == "number")
    if "general" in kinds:
        if pattern:
            return cell.value
        shown = cell.value
    elif pattern:
        first = next(i for i, (kind, _) in enumerate(parts) if kind == "number")
        last = max(i for i, (kind, _) in enumerate(parts) if kind == "number")
        if (any(kind != "number" for kind, _ in parts[first:last + 1])
                or not re.fullmatch(r"(?:#*0+|#+|#,##0)(?:\.0*#*)?%?", pattern)):
            return cell.value  # Interior literals, scaling, and other unsupported patterns.
        percent = "%" in pattern
        decimals = pattern.split(".", 1)[1].replace("%", "").replace(",", "") if "." in pattern else ""
        required = decimals.count("0")
        # Excel display rounding is decimal half-up, not Python float's
        # ties-to-even rounding. Keep the stored decimal through scaling.
        try:
            with localcontext() as context:
                context.prec = 400  # Bound work while retaining normal workbook precision.
                value = Decimal(cell.value) * (100 if percent else 1)
                value = value.quantize(Decimal(1).scaleb(-len(decimals)), rounding=ROUND_HALF_UP)
                if value == 0:
                    value = abs(value)
                shown = f"{value:{',' if ',' in pattern else ''}.{len(decimals)}f}"
        except InvalidOperation:
            return cell.value
        if "," not in pattern:
            whole, point, fraction = shown.partition(".")
            integer = pattern.split(".", 1)[0].rstrip("%")
            whole = ("-" if whole.startswith("-") else "") + whole.lstrip("-").zfill(integer.count("0"))
            shown = whole + point + fraction
        if len(decimals) > required:  # "#" decimals are optional digits
            whole, _, fraction = shown.partition(".")
            fraction = fraction.rstrip("0").ljust(required, "0")
            shown = whole + ("." + fraction if fraction else "")
        shown += "%" if percent else ""
    else:
        return cell.value
    first = next(i for i, (kind, _) in enumerate(parts) if kind in ("number", "general"))
    last = max(i for i, (kind, _) in enumerate(parts) if kind in ("number", "general"))
    prefix = "".join(value for kind, value in parts[:first] if kind == "text")
    suffix = "".join(value for kind, value in parts[last + 1:] if kind == "text")
    sign, shown = ("-", shown[1:]) if shown.startswith("-") else ("", shown)
    return (sign + prefix + shown + suffix).strip()


def inspect_workbook(raw: bytes, *, number_formats=False) -> DirectoryWorkbook:
    """Bounded cell values; number_formats also records each numeric cell's format code."""
    if not raw or len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("Choose a nonempty XLSX directory up to 30 MB.")
    try:
        with ZipFile(BytesIO(raw)) as archive:
            members = archive.infolist()
            names = [m.filename for m in members]
            if (len(names) > 2000 or len(names) != len(set(names))
                    or any(n.startswith("/") or "\\" in n or ".." in n.split("/") for n in names)
                    or sum(m.file_size for m in members) > MAX_EXPANDED_BYTES
                    or any(m.file_size > MAX_PART_BYTES or m.flag_bits & 1 for m in members)):
                raise ValueError("Workbook package exceeds the safe parsing budget or has unsafe parts.")
            if "xl/workbook.xml" not in names or "[Content_Types].xml" not in names:
                raise ValueError("Choose a valid XLSX workbook.")
            if any("vbaproject" in n.casefold() for n in names):
                raise ValueError("Macro-enabled workbooks are not supported. Save a macro-free XLSX copy.")
            budget = _XmlBudget()
            strings, total_text = [], 0
            string_parts, string_length = None, 0

            def shared_text(event, path, value):
                nonlocal string_parts, string_length, total_text
                if event == "start" and path == (S + "sst", S + "si"):
                    string_parts, string_length = [], 0
                elif event == "text" and string_parts is not None and path[-1] == S + "t":
                    string_length += len(value)
                    if string_length > 10000:
                        raise ValueError("Workbook shared text exceeds the review budget.")
                    string_parts.append(value)
                elif event == "end" and path == (S + "sst", S + "si"):
                    text = "".join(string_parts)
                    total_text += len(text)
                    if len(strings) >= MAX_CELLS or total_text > MAX_TEXT:
                        raise ValueError("Workbook shared text exceeds the review budget.")
                    strings.append(text)
                    string_parts = None

            if "xl/sharedStrings.xml" in names:
                _stream_xml(archive, "xl/sharedStrings.xml", budget, shared_text)
            relations, sheet_nodes, date1904 = _workbook_metadata(archive, names, budget)
            formats = _cell_formats(archive, names) if number_formats else ()
            sheets, total_cells, formulas = [], 0, 0
            for node in sheet_nodes:
                target, kind = relations.get(node.get(R + "id"), ("", ""))
                if not target or not target.startswith("xl/worksheets/") or not kind.endswith("/worksheet") or target not in names:
                    raise ValueError("Workbook has a missing, external or unsafe worksheet relationship.")
                cells, seen = [], set()
                cell, cell_path, cached, inline, cell_length, is_formula = None, (), [], [], 0, False

                def worksheet_cell(event, path, value):
                    nonlocal cell, cell_path, cached, inline, cell_length, is_formula
                    nonlocal total_cells, total_text, formulas
                    if event == "start" and path[-1] == S + "c":
                        if cell is not None:
                            raise ValueError("Workbook contains nested cells.")
                        coordinate = _coord(value.get("r"))
                        if coordinate in seen:
                            raise ValueError("Workbook contains duplicate cell coordinates.")
                        seen.add(coordinate)
                        total_cells += 1
                        if total_cells > MAX_CELLS:
                            raise ValueError("Workbook exceeds 100,000 stored cells. Remove unused formatting or split it.")
                        cell, cell_path = (coordinate, value.get("t", ""), value.get("s", "")), path
                        cached, inline, cell_length, is_formula = [], [], 0, False
                    elif cell is not None:
                        if event == "start" and path == (*cell_path, S + "f"):
                            is_formula = True
                        elif event == "text" and (path == (*cell_path, S + "v") or path[-1] == S + "t"):
                            cell_length += len(value)
                            if cell_length > 10000:
                                raise ValueError("Workbook cell text exceeds the review budget.")
                            (cached if path[-1] == S + "v" else inline).append(value)
                        elif event == "end" and path == cell_path:
                            coordinate, kind, style = cell
                            value = "".join(cached)
                            if kind == "s":
                                try:
                                    index = int(value)
                                    if index < 0:
                                        raise IndexError
                                    value = strings[index]
                                except (ValueError, IndexError) as exc:
                                    raise ValueError("Invalid workbook shared-string reference.") from exc
                            elif kind == "inlineStr":
                                value = "".join(inline)
                            elif kind == "b":
                                value = "Yes" if value == "1" else "No" if value == "0" else ""
                            elif kind == "e":
                                value = ""  # Failed formulas must not become contact identities.
                            value = value.strip()
                            total_text += len(value)
                            if len(value) > 10000 or total_text > MAX_TEXT:
                                raise ValueError("Workbook cell text exceeds the review budget.")
                            formulas += int(is_formula)
                            number_format = (formats[int(style)] if formats and kind in ("", "n")
                                             and style.isdigit() and len(style) <= 5
                                             and int(style) < len(formats) else "")
                            if value or is_formula:
                                cells.append(DirectoryCell(*coordinate, value, is_formula, number_format))
                            cell = None

                _stream_xml(archive, target, budget, worksheet_cell)
                sheets.append(DirectorySheet(node.get("name", ""), tuple(cells), node.get("state", "visible") != "visible"))
            if not sheets or len({s.name for s in sheets}) != len(sheets):
                raise ValueError("Workbook needs uniquely named worksheets.")
            notices = ["Only saved cell values are read. Links, macros, embedded objects and formulas are never executed."]
            if formulas:
                notices.append(f"{formulas} formula cells use their last saved values, which may be stale or blank. Check the proposed sites and contacts.")
            if any(s.hidden for s in sheets):
                notices.append("Hidden worksheets are marked and not selected automatically.")
            return DirectoryWorkbook(hashlib.sha256(raw).hexdigest(), tuple(sheets), tuple(notices), date1904)
    except (BadZipFile, KeyError, ET.ParseError, DefusedXmlException, zlib.error) as exc:
        raise ValueError("Workbook is invalid or contains unsafe XML; nothing was saved.") from exc


def suggest_matrix(sheet: DirectorySheet):
    """Find a plausible header and contact groups, never confirmed membership."""
    values = sheet.values()
    rows = sorted({r for r, _ in values})
    label_col = min((c for _, c in values), default=1)
    labels = {r: values.get((r, label_col), "") for r in rows}
    address = next((r for r in rows if "address" in labels[r].casefold()), 0)
    roles = [r for r in rows if re.search(r"manager|director|executive|administrator|engineer|supervisor|leadership|analyst|point of contact|sustainability|sales", labels[r], re.I)
             and not re.search(r"phone|email|address", labels[r], re.I)]
    boundary = min([*roles, *([address] if address else [])], default=50)
    counts = Counter(r for (r, c), value in values.items() if c > label_col and value)
    candidates = [r for r in rows if r < boundary and counts[r]]
    # A row labelled as the contract/site names wins over an earlier, equally
    # filled metadata row (Region, account code). Unlabelled sheets keep the
    # count-then-earliest rule; single-sheet import still allows an override.
    labelled = [r for r in candidates
                if re.match(r"\s*(contracts?|accounts?|clients?|facilit(?:y|ies)|sites?|hospitals?|locations?|"
                            r"buildings?|campus(?:es)?|propert(?:y|ies))\b", labels[r], re.I)
                and not re.search(r"\b(code|number|no\.?|id|region|area|zone|district)\b|#", labels[r], re.I)]
    header = max(labelled or candidates, key=lambda r: (counts[r], -r), default=rows[0] if rows else 1)
    groups = []
    for row in roles:
        next_role = next((r for r in roles if r > row), row + 5)
        phone = next((r for r in rows if row < r < min(next_role, row + 5) and re.search(r"phone|telephone|mobile", labels[r], re.I)), 0)
        email = next((r for r in rows if row < r < min(next_role, row + 5) and re.search(r"e.?mail", labels[r], re.I)), 0)
        groups.append({"Use": True, "Role": labels[row], "Name row": row, "Phone row": phone, "Email row": email})
    return header, label_col, address, groups


def contact_value(value):
    """Normalize empty contact cells without changing ordinary workbook data."""
    value = str(value if value is not None else "").strip()
    if re.fullmatch(r"0(?:\.0+)?", value):
        return ""
    return value


def unnamed_contact_details(sheet: DirectorySheet, header_row: int, label_column: int,
                            groups: list[dict]) -> tuple[tuple[str, str], ...]:
    """Coordinates/roles of detail cells without a named person to own them.

    This is only an import warning; the workbook is unchanged and the review
    screen keeps every source cell. It does not turn a phone into an identity.
    """
    values = sheet.values()
    unknown = {}
    for column in sorted({c for r, c in values if r == header_row and c > label_column}):
        title = values.get((header_row, column), "").strip()
        if not title or re.fullmatch(r"(?:grand\s+)?totals?|summary", title, re.I):
            continue
        for group in groups:
            if not group.get("Use"):
                continue
            name_row = int(group.get("Name row") or 0)
            if name_row and contact_value(values.get((name_row, column), "")):
                continue
            role = str(group.get("Role") or "").strip()
            for key in ("Phone row", "Email row"):
                detail_row = int(group.get(key) or 0)
                if detail_row and contact_value(values.get((detail_row, column), "")):
                    unknown[(f"{column_name(column)}{detail_row}", role)] = None
    return tuple(unknown)


def matrix_sites(workbook: DirectoryWorkbook, sheet: DirectorySheet, header_row: int, label_column: int,
                 address_row: int, groups: list[dict]) -> tuple[DirectorySite, ...]:
    values = sheet.values()
    sites = []
    for column in sorted({c for r, c in values if r == header_row and c > label_column}):
        title = values.get((header_row, column), "").strip()
        if not title or re.fullmatch(r"(?:grand\s+)?totals?|summary", title, re.I):
            continue
        source = f"{workbook.sha256}:{sheet.name}!{column_name(column)}{header_row}"
        contacts = []
        for group in groups:
            if not group.get("Use"):
                continue
            role = str(group.get("Role") or "").strip()
            if not role:
                raise ValueError("Give every included contact group a role.")
            def at(key):
                return contact_value(values.get((int(group.get(key) or 0), column), ""))
            fields = (at("Name row"), at("Phone row"), at("Email row"))
            if fields[0]:  # A phone/email without a name is evidence, not a person.
                coordinates = ",".join(f"{column_name(column)}{int(group[k])}" for k in ("Name row", "Phone row", "Email row") if group.get(k))
                contacts.append(DirectoryContact(role, *fields, source=f"{workbook.sha256}:{sheet.name}!{coordinates}"))
        sites.append(DirectorySite("site-" + hashlib.sha256(source.encode()).hexdigest()[:24], title,
                                   address=values.get((address_row, column), ""), contacts=tuple(contacts), source=source))
    if not sites or len(sites) > MAX_SITES:
        raise ValueError("Choose a header with between 1 and 500 site columns.")
    return tuple(sites)


def sheet_findings(workbook, selected):
    """A tab name is not proof that copied template columns belong to a contract."""
    def titles(sheet):
        header, label, _, _ = suggest_matrix(sheet)
        return {" ".join(c.value.casefold().split()) for c in sheet.cells
                if c.row == header and c.column > label and c.value}
    selected_titles = titles(selected)
    findings = []
    for sheet in workbook.sheets:
        if sheet.name == selected.name or sheet.summary:
            continue
        overlap = selected_titles & titles(sheet)
        if overlap:
            findings.append(f"{len(overlap)} proposed site name(s) also appear on worksheet {sheet.name}. Confirm which contract owns them; copied worksheet headings are not proof of membership.")
    header, label, _, groups = suggest_matrix(selected)
    for coordinate, role in unnamed_contact_details(selected, header, label, groups):
        findings.append(f"{selected.name}!{coordinate}: {role} has phone/email detail but no named contact. The source cell remains available for manual review and is not automatically imported.")
    contact_rows = {int(g[k]) for g in groups for k in ("Name row", "Phone row", "Email row") if g[k]}
    if not any(contact_value(c.value) for c in selected.cells if c.row in contact_rows and c.column > 1):
        findings.append("No populated leadership/contact records were found for the suggested roles. Check that this tab is current rather than an unfinished template.")
    return tuple(findings)


_PHONE = re.compile(r"(?P<number>\+?\(?\d[\d\s().\-/]*\d\)?)(?:\s*(?:ext\.?|extension|x)\s*(?P<extension>\d+))?", re.I)


def _phone_identity(value):
    """A phone value with each number reduced to its digits and extension.

    Only phone punctuation and extension syntax are ignored: a note such as
    "(after hours)" stays part of the value, and a run of fewer than seven
    digits keeps its spelling.
    """
    def digits(match):
        found = re.sub(r"\D", "", match.group("number"))
        if len(found) < 7:
            return match.group()
        found = found[1:] if len(found) == 11 and found.startswith("1") else found
        return found + ("x" + match.group("extension") if match.group("extension") else "")
    return " ".join(_PHONE.sub(digits, value.strip()).casefold().split())


def same_contact_value(field, value, other):
    """Contact fields compare by case and spacing; a phone number also ignores its punctuation."""
    if field == "phone":
        return _phone_identity(value) == _phone_identity(other)
    return " ".join(value.casefold().split()) == " ".join(other.casefold().split())


def contact_source_union(*sources):
    """Keep newest complete references and the first when it fits beside them.

    Shared directory revisions retain their earlier provenance snapshots. A
    current contact needs a bounded summary, in both workbook import routes,
    so routine corrections never make an otherwise valid record unsavable.
    """
    # Semicolons are valid worksheet-name characters. Only a known workbook
    # fingerprint or report identity begins a new stored reference; unknown
    # legacy text stays opaque rather than being split into invented pieces.
    references = [s for source in sources
                  for s in re.split(r";(?=(?:[0-9a-f]{64}|report):)", source) if s]
    # A correction may reuse an older workbook. Keep that reference recent
    # instead of discarding it merely because it already appears in history.
    parts = list(dict.fromkeys(reversed(references)))[::-1]
    if len(";".join(parts)) <= MAX_CONTACT_SOURCE_TEXT or len(parts) < 2:
        return ";".join(parts)
    first, newest = references[0], parts[-1]
    if len(newest) > MAX_CONTACT_SOURCE_TEXT:
        return newest  # never split a legacy reference; normal record limits still apply
    # An accepted legacy anchor may itself fill the entire summary budget.
    # Its earlier revision stays intact; it cannot displace the current source.
    anchor = [first] if first != newest and len(first) + 1 + len(newest) <= MAX_CONTACT_SOURCE_TEXT else []
    kept, size = [], len(first) if anchor else 0
    for part in reversed(parts):
        if part in anchor:
            continue
        addition = len(part) + bool(size)
        if size + addition > MAX_CONTACT_SOURCE_TEXT:
            break
        kept.insert(0, part)
        size += addition
    return ";".join((*anchor, *kept))


def proposed_contacts(existing, incoming):
    """Blank updates cannot erase saved details or attach an old phone to a new person.

    Identical values keep the saved record (and its provenance); a reformatted
    phone number is the same value. When a role repeats, each person is matched
    by name, so re-importing the same people never duplicates them; an
    unmatched person is added for review.
    """
    def same(value, other):
        return " ".join(value.casefold().split()) == " ".join(other.casefold().split())

    result = list(existing)
    saved = len(result)
    for contact in incoming:
        if any(same(c.role, contact.role) and all(same_contact_value(f, getattr(c, f), getattr(contact, f))
                                                  for f in ("name", "phone", "email")) for c in result):
            continue
        matches = [i for i in range(saved) if same(result[i].role, contact.role)]
        repeated = len(matches) > 1 or sum(same(c.role, contact.role) for c in incoming) > 1
        if repeated:
            matches = [i for i in matches if contact.name.strip() and same(result[i].name, contact.name)]
        if len(matches) == 1:
            index = matches[0]
            old = result[index]
            same_person = not contact.name or same(contact.name, old.name)
            if same_person:
                merged = {"name": contact.name or old.name, "email": contact.email or old.email,
                          "phone": old.phone if old.phone and same_contact_value("phone", old.phone, contact.phone)
                          else contact.phone or old.phone}
                if all(merged[f] == getattr(old, f) for f in merged):
                    continue  # nothing new for this person; keep the saved record
                contact = replace(contact, **merged,
                                  source=contact_source_union(old.source, contact.source))
            result[index] = contact
        else:
            result.append(contact)
    return tuple(result)


def _contract_identity(contract):
    library._contract_directory(contract)  # Preserve the shared length/blank validation.
    return " ".join(contract.casefold().split())


def canonical_contract(contract):
    """Canonical spelling only; no fuzzy aliases or routing changes."""
    from app import contracts
    identity = _contract_identity(contract)
    return next((name for name in contracts.contract_names() if _contract_identity(name) == identity),
                " ".join(contract.split()))


@dataclass(frozen=True)
class DirectoryReadProblem:
    storage_key: str
    message: str


def _directory_records(*, unavailable=None):
    """Contain a damaged manifest without treating it as an empty directory.

    Direct reads/writes still fail for that record. Discovery may skip it, but
    callers rendering choices can show the scoped problems from the same scan.
    """
    root = library._root() / "directory"
    records = []
    for path in sorted(root.glob("*/manifest.json")):
        try:
            # Enumerate and stat current paths on every scan. Concurrent new,
            # replaced, archived or damaged identities must remain visible.
            state = _discovery_state(path)
            if library._contract_directory(state.contract) != path.parent.name:
                raise library.LibraryError("Directory contract identity mismatch.")
        except library.LibraryError as exc:
            # A reset/foreign QA path is not a corrupt record. Revalidate the
            # isolation boundary outside the containment handler and propagate.
            library._qa_path_guard(path)
            if unavailable is not None:
                unavailable.append(DirectoryReadProblem(path.parent.name, str(exc)))
            continue
        records.append((path.parent, state))
    return tuple(records)


def _path(contract, *, creating=False):
    """Reuse old case-sensitive storage paths, keeping history in place.

    Exact legacy names remain addressable if pre-existing directories collide.
    New saves cannot create another case/whitespace variant of a known record.
    """
    identity = _contract_identity(contract)
    direct = library._root() / "directory" / library._contract_directory(contract)
    if (direct / "manifest.json").exists():
        if _discovery_state(direct / "manifest.json").contract != contract:
            raise library.LibraryError("Directory contract identity mismatch.")
        return direct
    unavailable = []
    matches = [(path, state) for path, state in _directory_records(unavailable=unavailable)
               if _contract_identity(state.contract) == identity]
    if len(matches) == 1:
        return matches[0][0]
    if matches:
        for label in (contract, canonical_contract(contract)):
            exact = [path for path, state in matches if state.contract == label]
            if len(exact) == 1:
                return exact[0]
        raise library.LibraryError("More than one saved contact list uses this contract name. Open the saved directory and archive the duplicate by its original name.")
    if creating and unavailable:
        # An unreadable legacy manifest may have used another spelling of this
        # contract. Never create a competing identity merely because discovery
        # could not read it. Existing healthy records can still be updated.
        raise library.LibraryError("A saved directory could not be read. Recover its contract identity before creating another shared directory; existing data was preserved.")
    return library._root() / "directory" / library._contract_directory(canonical_contract(contract))


def _state(value):
    try:
        # Dataclasses do not validate types. Check the shapes used by directory
        # selection/editing before allowing one record into a shared catalog.
        def text_fields(record, names):
            if any(not isinstance(getattr(record, name), str) for name in names):
                raise ValueError("Invalid directory text field.")

        if (not isinstance(value["sites"], (list, tuple))
                or not isinstance(value.get("contract_contacts", ()), (list, tuple))):
            raise ValueError("Invalid directory sites or contacts.")
        sites = tuple(DirectorySite(**(s | {"aliases": tuple(s.get("aliases", ())),
                      "contacts": tuple(DirectoryContact(**c) for c in s.get("contacts", ())) })) for s in value["sites"])
        state = DirectoryState(value["contract"], value["revision"], sites, value["actor"], value["updated_at"],
                               value.get("source_sha256", ""), value.get("source_sheet", ""), value.get("action", "save"),
                               value.get("archived", False),
                               tuple(DirectoryContact(**c) for c in value.get("contract_contacts", ())))
        text_fields(state, ("contract", "actor", "updated_at", "source_sha256", "source_sheet", "action"))
        _contract_identity(state.contract)
        if type(state.revision) is not int or state.revision < 1 or type(state.archived) is not bool:
            raise ValueError("Invalid directory revision or archive state.")
        for raw, site in zip(value["sites"], sites):
            text_fields(site, ("key", "title", "address", "source"))
            library._valid_key(site.key)
            if (type(site.active) is not bool or not isinstance(raw.get("aliases", ()), (list, tuple))
                    or not isinstance(raw.get("contacts", ()), (list, tuple))
                    or any(not isinstance(alias, str) for alias in site.aliases)):
                raise ValueError("Invalid directory site aliases or active state.")
        for contact in (*state.contract_contacts, *(c for site in sites for c in site.contacts)):
            text_fields(contact, ("role", "name", "phone", "email", "source"))
        return state
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise library.LibraryError("Saved site directory could not be read; existing data was preserved.") from exc


def load_directory(contract, revision=None, *, include_archived=False, fresh=False):
    """fresh: read the stored file itself, never an earlier read of this run."""
    if revision is not None and (type(revision) is not int or revision < 1):
        raise ValueError("Invalid directory revision.")
    path = _path(contract) / (f"history/{revision:08d}.json" if revision else "manifest.json")
    if not path.exists() and revision is None:
        return None
    state = _state(library._read(path)) if fresh else _discovery_state(path)
    if _contract_identity(state.contract) != _contract_identity(contract):
        raise library.LibraryError("Directory contract identity mismatch.")
    if revision is None and state.archived and not include_archived:
        # Archiving one legacy spelling must not hide the remaining live list
        # for the same canonical contract from report setup.
        live = [other for _, other in _directory_records()
                if not other.archived and _contract_identity(other.contract) == _contract_identity(contract)]
        if len(live) > 1:
            raise library.LibraryError("More than one active contact list uses this contract name. Archive the duplicate lists by their original names.")
        return live[0] if live else None
    return state


def directory_contracts(*, include_archived=False, unavailable=None):
    # Ordinary use lists directories, so the 30-day workbook retention (#291)
    # runs here at most hourly even when no further import is saved.
    from app.monthly_report_directory_retention import expire_quietly
    expire_quietly()
    states = [state for _, state in _directory_records(unavailable=unavailable)]
    if include_archived:
        # Keep legacy colliding records individually reachable for recovery.
        return tuple(sorted({state.contract for state in states}, key=lambda name: (name.casefold(), name)))
    result = {}
    for state in sorted(states, key=lambda state: (state.contract.casefold(), state.contract)):
        if not state.archived:
            result.setdefault(_contract_identity(state.contract), canonical_contract(state.contract))
    return tuple(sorted(result.values(), key=str.casefold))


def _identity_text(value):
    return " ".join(value.casefold().split())


def contact_identity_conflicts(sites, contract_contacts=()):
    """Same-person rows whose details disagree, and duplicate rows, per scope.

    A person is identified by name within one site (or the contract-wide
    list), the same name matching proposed_contacts uses. Rows for one named
    person conflict when both populate a phone or email with different
    values (compared with same_contact_value, so a reformatted number is
    not a conflict); exact duplicate rows and one person's details split
    across rows (each row carrying only part of the details) are duplicates
    to merge. One person may hold two roles with the same details, and may
    serve different sites with different details, without conflict. Unnamed
    rows have no person identity; only exact duplicates are flagged.
    """
    conflicts = []
    scopes = [(site.title, site.contacts) for site in sites]
    if contract_contacts:
        scopes.append(("Contract-wide contacts", contract_contacts))
    for scope, contacts in scopes:
        by_name, unnamed = {}, {}
        for contact in contacts:
            name = _identity_text(contact.name)
            if name:
                by_name.setdefault(name, []).append(contact)
            else:
                key = (_identity_text(contact.role), _phone_identity(contact.phone),
                       _identity_text(contact.email))
                unnamed.setdefault(key, []).append(contact)
        for rows in unnamed.values():
            if len(rows) > 1:
                conflicts.append(
                    f"{scope}: the {rows[0].role} contact row is listed more than once. Keep one row.")
        for rows in by_name.values():
            if len(rows) < 2:
                continue
            person = rows[0].name
            row_keys = {(_identity_text(c.role), _phone_identity(c.phone),
                         _identity_text(c.email)) for c in rows}
            if len(row_keys) == 1:
                conflicts.append(
                    f"{scope}: the contact row for {person} ({rows[0].role}) is listed "
                    "more than once. Keep one row.")
                continue
            differing = []
            for field in ("phone", "email"):
                distinct = []
                for contact in rows:
                    value = getattr(contact, field)
                    if value.strip() and not any(
                            same_contact_value(field, value, seen) for seen in distinct):
                        distinct.append(value)
                if len(distinct) > 1:
                    differing.append(f"{field}: {' vs '.join(sorted(distinct))}")
            if differing:
                conflicts.append(
                    f"{scope}: {person} has conflicting contact details "
                    f"({'; '.join(differing)}). Review that person and keep one row "
                    "with the correct details.")
                continue
            signatures = {(_phone_identity(c.phone) if c.phone.strip() else "",
                           _identity_text(c.email)) for c in rows}
            if len(signatures) > 1:
                details = []
                for field in ("phone", "email"):
                    values = sorted({getattr(c, field) for c in rows if getattr(c, field).strip()})
                    if values:
                        details.append(f"{field}: {', '.join(values)}")
                conflicts.append(
                    f"{scope}: {person} is listed in more than one row with details "
                    f"split between them ({'; '.join(details)}). "
                    "Keep one row with the complete details.")
    return tuple(conflicts)


def _directory_content_equal(sites, contacts, current):
    """Same reviewed content, ignoring provenance spellings and phone formatting."""
    def contact_key(contact):
        return (_identity_text(contact.role), _identity_text(contact.name),
                _phone_identity(contact.phone), _identity_text(contact.email))

    def site_key(site):
        return (site.key, _identity_text(site.title),
                tuple(sorted(_identity_text(alias) for alias in site.aliases)),
                _identity_text(site.address), site.active,
                tuple(contact_key(c) for c in site.contacts))

    return ([site_key(s) for s in sites] == [site_key(s) for s in current.sites]
            and [contact_key(c) for c in contacts]
            == [contact_key(c) for c in current.contract_contacts])


def _validate_contacts(contacts):
    if len(contacts) > MAX_CONTACTS or any(
        len(getattr(c, field)) > 2000
        for c in contacts for field in ("role", "name", "phone", "email", "source")
    ):
        raise ValueError("Contact record exceeds its review budget.")
    if any(not c.role.strip() for c in contacts):
        raise ValueError("Every contact needs a role.")


def _validate_records(contract, sites, contract_contacts):
    """Use the same current record limits for normal saves and recovery."""
    if len(sites) > MAX_SITES:
        raise ValueError("Confirm no more than 500 sites.")
    if contract_contacts is not None:
        _validate_contacts(contract_contacts)
    for site in sites:
        library._valid_key(site.key)
        if len(site.title) > 200 or len(site.address) > 2000 or len(site.contacts) > MAX_CONTACTS or len(site.aliases) > 30:
            raise ValueError("Site record exceeds its review budget.")
        _validate_contacts(site.contacts)
    # Reuse the explicit facility identity/alias ambiguity checks without inferring scope.
    if sites:
        ReportProfile(contract, "directory-check", "Directory validation", tuple(s.facility for s in sites), "multi_site")


def save_directory(contract, sites, *, expected_revision, actor, confirmed, raw=None,
                   source_sha256="", source_sheet="", action="save", _archived=False,
                   contract_contacts=None):
    actor = library._confirmation(actor, confirmed)
    sites = tuple(sites)
    if contract_contacts is not None:
        contract_contacts = tuple(contract_contacts)
    _validate_records(contract, sites, contract_contacts)
    if raw is not None:
        inspection = _inspect_import(raw)
        if source_sha256 != inspection.sha256 or source_sheet not in {s.name for s in inspection.sheets}:
            raise ValueError("Directory source no longer matches the reviewed workbook.")
    elif source_sha256 and not re.fullmatch(r"[0-9a-f]{64}", source_sha256):
        raise ValueError("Invalid directory source fingerprint.")
    identity = _contract_identity(contract)
    # One lock covers every casing, including concurrent first saves.
    lock = library._root() / "directory_locks" / library._contract_directory(identity)
    with library._locked(lock):
        path = _path(contract, creating=True)
        current = load_directory(contract, include_archived=True, fresh=True)
        if expected_revision != (current.revision if current else 0):
            raise library.RevisionConflict("Someone changed this directory. Reload and review the new version before saving.")
        contacts = contract_contacts if contract_contacts is not None else (current.contract_contacts if current else ())
        _validate_contacts(contacts)
        if not sites and not contacts:
            raise ValueError("Confirm at least one site or contract-wide contact.")
        # Reviewed saves never persist a same-person contradiction or duplicate
        # rows silently; restoring or archiving a legacy record stays possible
        # so its conflicts can be reviewed and resolved, not trapped.
        if action in ("save", "workbook-import"):
            conflicts = contact_identity_conflicts(sites, contacts)
            if conflicts:
                raise ValueError("Resolve the contact identity conflicts before saving: "
                                 + " ".join(conflicts))
        # Re-saving the reviewed content unchanged is a no-op, not a new
        # revision; provenance-only restatements keep the saved record.
        if (current is not None and action == "save" and not _archived
                and _directory_content_equal(sites, contacts, current)):
            if raw is not None:
                from app.monthly_report_directory_retention import store_import
                store_import(source_sha256, raw)
            return current
        # Preserve legacy spelling when updating its existing history so a
        # separately saved collision remains explicitly addressable.
        stored_contract = current.contract if current else canonical_contract(contract)
        state = DirectoryState(stored_contract, expected_revision + 1, sites, actor, library._now(), source_sha256, source_sheet, action, _archived, contacts)
        encoded = library._store_json_bytes({"schema": 1, **asdict(state)})
        if raw is not None:
            # Kept 30 days after its latest import (#291); history never reads it.
            from app.monthly_report_directory_retention import store_import
            store_import(source_sha256, raw)
        library._atomic_write(path / "history" / f"{state.revision:08d}.json", encoded)
        library._atomic_write(path / "manifest.json", encoded)
    from app.monthly_report_directory_retention import expire_quietly
    expire_quietly()
    return state


def merge_sites(existing, incoming):
    """Only explicit keys link identities; omitted existing sites are retained."""
    if len({s.key for s in incoming}) != len(incoming):
        raise ValueError("Two imported columns link to one site. Confirm aliases in one record instead.")
    result = {s.key: s for s in existing}
    result.update({s.key: s for s in incoming})
    return tuple(result.values())


def restore_directory(contract, revision, *, expected_revision, actor, confirmed):
    actor = library._confirmation(actor, confirmed)
    prior = load_directory(contract, revision)
    return save_directory(contract, prior.sites, expected_revision=expected_revision, actor=actor, confirmed=confirmed,
                          source_sha256=prior.source_sha256, source_sheet=prior.source_sheet, action=f"restore:{revision}",
                          contract_contacts=prior.contract_contacts)


def archive_directory(contract, *, expected_revision, actor, confirmed):
    actor = library._confirmation(actor, confirmed)
    current = load_directory(contract, include_archived=True)
    if current is None:
        raise library.LibraryError("That contact list no longer exists.")
    if current.revision != expected_revision:
        raise library.RevisionConflict("Someone changed this directory. Reload and review the new version before archiving.")
    return save_directory(contract, current.sites, expected_revision=expected_revision, actor=actor, confirmed=confirmed,
                          source_sha256=current.source_sha256, source_sheet=current.source_sheet,
                          action="archive", _archived=True, contract_contacts=current.contract_contacts)


CONTACT_SPEC = BlockSpec("contact_matrix", "table", columns=tuple(
    ColumnSpec(key, title) for key, title in (("facility", "Facility"), ("role", "Role"), ("name", "Name"), ("phone", "Phone"), ("email", "Email"))))


def facility_names(facility):
    """Exact display names/confirmed aliases, with only case/space normalization."""
    return {" ".join(n.casefold().split()) for n in (facility.title, *facility.aliases) if n.strip()}


def available_sites(catalog, state):
    """A partial directory supplements the catalog; explicit retirements win.

    A unique name/alias overlap avoids duplicate choices, not an automatic
    change to any report's membership. Ambiguous overlaps remain visible.
    """
    if state is None:
        return tuple(catalog)
    result = [s.facility for s in state.sites if s.active]
    by_key = {s.key for s in state.sites}
    matches = {
        f.key: tuple(s.key for s in state.sites if facility_names(f) & facility_names(s))
        for f in catalog
    }
    counts = Counter(k for keys in matches.values() for k in keys)
    for facility in catalog:
        keys = matches[facility.key]
        if facility.key in by_key or (len(keys) == 1 and counts[keys[0]] == 1):
            continue
        result.append(facility)
    return tuple(result)


def suggest_contact_bindings(state, facilities, confirmed=None):
    """Suggest unique exact-name matches; applying contacts still needs review.

    Saved links/identities take precedence. A retired saved link stays unresolved
    instead of being retargeted to a different person/site with a similar name.
    """
    confirmed = confirmed or {}
    all_sites = {s.key: s for s in state.sites}
    active = {k: s for k, s in all_sites.items() if s.active}
    result, candidates = {}, {}
    for facility in facilities:
        if facility.key in confirmed or facility.key in all_sites:
            key = confirmed.get(facility.key, facility.key)
            result[facility.key] = key if key in active else ""
        else:
            candidates[facility.key] = tuple(k for k, s in active.items() if facility_names(facility) & facility_names(s))
    counts = Counter(k for keys in candidates.values() for k in keys)
    reserved = set(result.values())
    for key, matches in candidates.items():
        result[key] = matches[0] if len(matches) == 1 and counts[matches[0]] == 1 and matches[0] not in reserved else ""
    return result


def contact_block(state: DirectoryState, facilities: tuple[Facility, ...], bindings=None):
    by_id = {s.key: s for s in state.sites}
    bindings = bindings or {}
    rows = [(f"{state.contract} (contract-wide)", c.role, c.name, c.phone, c.email)
            for c in state.contract_contacts]
    missing, used, links = [], set(), []
    for facility in facilities:
        site = by_id.get(bindings.get(facility.key, facility.key))
        if not site or not site.active:
            # A contract-only directory makes no claims about site membership.
            # Once any sites are recorded, preserve the explicit match review.
            if state.sites or not state.contract_contacts:
                missing.append(facility.title)
            continue
        if site.key in used:
            raise ValueError("Two report facilities link to one directory site. Review membership and aliases first.")
        used.add(site.key)
        links.append(f"directory-site:{facility.key}:{site.key}")
        rows.extend((facility.title, c.role, c.name, c.phone, c.email) for c in site.contacts)
    reference = f"directory:{library._contract_directory(state.contract)}:{state.revision}"
    return ResolvedBlock("contact_matrix", "This month", rows=tuple(rows), references=(reference, *links)), tuple(missing)


def apply_contacts(draft, block, *, keep_report_rows=False):
    """Apply reviewed shared rows without replacing independent report content.

    Exact historical directory references and row positions prove which rows
    belong to the shared directory. An unproved edit is a review choice, not
    permission to discard it. This guard also runs before the sidebar save.

    keep_report_rows is for the explicit "Save contacts to directory and
    report" only (owner decision, 10 Nov 2026): rows the directory cannot prove
    it owns are kept, in their order, after the directory rows, instead of
    pausing the save. Nothing typed into the report is lost; stale rows are
    removed by hand. Automatic fills and refreshes never pass it, so they still
    leave report-owned rows untouched. People are never matched by name.
    """
    destinations = [(section, spec) for section in draft.sections for spec in section.blocks
                    if spec.key == "contact_matrix"]
    if not destinations:
        raise ValueError("The saved design has no contact-matrix destination. Add it in the advanced layout editor first.")
    if block.key != "contact_matrix":
        raise ValueError("Only a contact-matrix block can be applied to directory contacts.")

    def review(message):
        raise ValueError("Directory Apply paused: " + message
                         + " Keep this report unchanged, or review its contact content in the report editor and retry.")

    # Directory lookup accepts case/space aliases and retains the original
    # stored spelling in provenance. Validate against that resolved identity,
    # not the report's display spelling (never normalize a foreign reference).
    selected_directory = load_directory(draft.profile.contract)
    contract_id = library._contract_directory(
        selected_directory.contract if selected_directory else draft.profile.contract)
    incoming_versions = [m for ref in block.references
                         if (m := re.fullmatch(r"directory:([^:]+):([1-9][0-9]*)", ref))]
    if (len(incoming_versions) > 1
            or any(match[1] != contract_id for match in incoming_versions)):
        review("the selected directory belongs to a different contract.")
    if any(len(row) != 5 for row in block.rows):
        review("the shared contact table has an unexpected column layout.")
    current = next((b for b in draft.blocks if b.key == "contact_matrix"), None)
    # A new report starts with an empty, unreviewed "Omit" contact block. Only an
    # omission that holds content or review provenance is a deliberate choice
    # (the same test apply_defaults uses before it fills a report).
    deliberate_omit = current is not None and current.source == "Omit" and bool(
        current.references or current.reviewed_fingerprint or current.client_reviewed_fingerprint
        or current.text.strip() or current.rows or any(t.rows for t in current.extra_tables)
        or current.asset_hashes or current.org_nodes)
    if deliberate_omit or any(not s.included for s, _ in destinations):
        review("this report intentionally omits its contact section.")
    if current and any(ref.startswith(("directory-pending-correction:", "directory-add-intent:"))
                       for ref in current.references):
        review("a report-only contact edit is still pending.")

    spec = destinations[0][1]
    if spec.columns and spec.columns[:5] != CONTACT_SPEC.columns:
        review("custom contact columns cannot be mapped to the five shared fields.")
    width = max(5, len(spec.columns))
    if current and any(len(row) > width for row in current.rows):
        review("some report-only contact cells have no matching column.")
    rows = block.rows
    if current:
        versions = [m for ref in current.references
                    if (m := re.fullmatch(r"directory:([^:]+):([1-9][0-9]*)", ref))]
        if (len(versions) > 1 or any(m[1] != contract_id for m in versions)):
            review("this report has a conflicting directory source.")
        if current.source not in ("This month", "Library") and (
                current.rows or current.text or current.extra_tables or current.asset_hashes):
            review("the existing contact block has a separate source.")
        baseline = ()
        linked = {}
        if versions:
            for ref in current.references:
                match = re.fullmatch(r"directory-site:([^:]+):([^:]+)", ref)
                if match:
                    if match[1] in linked:
                        review("a site has more than one saved directory identity.")
                    linked[match[1]] = match[2]
            previous = load_directory(draft.profile.contract, int(versions[0][2]))
            if previous is None or library._contract_directory(previous.contract) != versions[0][1]:
                review("the previous directory version cannot be verified.")
            historical, _ = contact_block(previous, draft.profile.facilities, linked)
            source_refs = tuple(ref for ref in current.references
                                if ref.startswith(("directory:", "directory-site:")))
            if historical.references != source_refs:
                review("the previous site links cannot be verified.")
            baseline = historical.rows
            if (len(current.rows) < len(baseline)
                    or any(tuple(row[:5]) != expected for row, expected in zip(current.rows, baseline))):
                review("directory-owned rows were edited or reordered in this report.")
        elif current.rows and not keep_report_rows:
            review("existing contact rows have no verified directory identity.")

        report_rows = current.rows[len(baseline):]
        old_links = {ref.split(":")[1]: ref.split(":")[2] for ref in current.references
                     if ref.startswith("directory-site:") and len(ref.split(":")) == 3}
        new_links = {ref.split(":")[1]: ref.split(":")[2] for ref in block.references
                     if ref.startswith("directory-site:") and len(ref.split(":")) == 3}
        if report_rows and (set(new_links) - set(old_links)) and not keep_report_rows:
            review("a newly covered site also has report-only rows; review the scope.")
        if any(key in new_links and new_links[key] != site for key, site in old_links.items()):
            review("a saved site identity changed.")
        # Extra cells are row-position-owned only while the shared role/name
        # identities stay in the same positions. Never match people by name.
        if width > 5:
            attached = any(any(cell for cell in row[5:]) for row in current.rows[:len(baseline)])
            if attached and (len(rows) != len(baseline) or any(
                    row[:3] != baseline[index][:3] for index, row in enumerate(rows))):
                review("shared contact rows changed position while custom cells are attached.")
            rows = tuple((*row, *(current.rows[index][5:] if index < len(baseline) else ()),
                          *("" for _ in range(width - len(row) -
                                              (len(current.rows[index][5:]) if index < len(baseline) else 0))))
                         for index, row in enumerate(rows))
        rows = (*rows, *report_rows)
        retained_refs = tuple(ref for ref in current.references
                              if not ref.startswith(("directory:", "directory-site:", "report-directory-undo:")))
        block = replace(current, source=block.source, rows=rows,
                        references=tuple(dict.fromkeys((*block.references, *retained_refs))),
                        reviewed_fingerprint="", client_reviewed_fingerprint="")
    elif width > 5:
        rows = tuple((*row, *("" for _ in range(width - 5))) for row in rows)
        block = replace(block, rows=rows)

    # Preserve an image-capable contact page and an extended schema instead
    # of silently changing the approved report design.
    keep_spec = bool(spec.columns != CONTACT_SPEC.columns
                     or (current and (current.asset_hashes or current.asset_instances)))
    sections = tuple(replace(section, included=True, blocks=tuple(
        (specification if keep_spec else CONTACT_SPEC) if specification.key == "contact_matrix"
        else specification for specification in section.blocks))
        if any(item.key == "contact_matrix" for item in section.blocks) else section
        for section in draft.sections)
    blocks = {item.key: item for item in draft.blocks}
    blocks["contact_matrix"] = block
    return replace(draft, sections=sections, blocks=tuple(blocks.values()))


def automatically_keep_directory_contact_edits(profile, before, after, actor):
    """Promote only exact site-scoped edits of a known shared contact copy.

    Original row position within the verified directory version establishes
    identities. New rows can be appended only to exact selected site matches,
    with role and name completed; no person is matched by display name.
    """
    intent = f"directory-add-intent:{profile.key}"
    intentional_add = intent in before.references or intent in after.references
    if (before.source not in (("Library", "This month") if intentional_add else ("Library",))
            or after.source != "This month"
            or before.rows == after.rows or before.extra_tables or after.extra_tables
            or len(after.rows) < len(before.rows)
            or not actor.strip()):
        return None
    refs = tuple(value for value in before.references if value != intent)
    versions = [re.fullmatch(r"directory:([^:]+):([1-9][0-9]*)", item) for item in refs]
    versions = [m for m in versions if m]
    if len(versions) != 1:
        return None
    bindings = {}
    for reference in refs:
        link = re.fullmatch(r"directory-site:([^:]+):([^:]+)", reference)
        if link:
            if link[1] in bindings:
                return None
            bindings[link[1]] = link[2]
        elif reference != versions[0][0]:
            return None
    if len(bindings) != len(profile.facilities):
        return None
    old = load_directory(profile.contract, int(versions[0][2]))
    if (not old or library._contract_directory(old.contract) != versions[0][1]):
        return None
    expected, missing = contact_block(old, profile.facilities, bindings)
    if (missing or expected.references != refs
            or (before.rows[:len(expected.rows)] != expected.rows if intentional_add
                else before.rows != expected.rows)):
        return None
    # Do not edit or delete contract-wide contacts through a site row; do not
    # silently change a row's facility identity. Other sites' records are
    # left untouched even if the shared directory changed since this report.
    changes = {}
    if len(old.contract_contacts) > len(before.rows):
        return None
    if any(after.rows[i] != before.rows[i] for i in range(len(old.contract_contacts))):
        return None
    offset = len(old.contract_contacts)
    old_sites = {site.key: site for site in old.sites}
    for facility in profile.facilities:
        site_key = bindings[facility.key]
        site = old_sites.get(site_key)
        if not site:
            return None
        count = len(site.contacts)
        previous, current = before.rows[offset:offset+count], after.rows[offset:offset+count]
        if len(current) != count or any(len(row) != 5 for row in current):
            return None
        if any(row[0] != facility.title or not row[1].strip() for row in current):
            return None
        if current != previous:
            if Counter(current) == Counter(previous):
                # A visible row reorder changes report presentation, not the
                # persistent identity of individual shared contacts. Treat
                # the whole action as report-only rather than rewriting
                # stored people by their old row position.
                return None
            changed = tuple(replace(contact, role=row[1], name=row[2],
                                    phone=row[3], email=row[4])
                            for contact, row in zip(site.contacts, current))
            changes[site_key] = (site.contacts, changed)
        offset += count
    if offset != len(expected.rows):
        return None
    if len(after.rows) > len(expected.rows) and not intentional_add:
        # An ordinary report-only addition is not a directory instruction.
        return None
    by_title = {facility.title: bindings[facility.key] for facility in profile.facilities}
    if len(by_title) != len(profile.facilities):
        return None
    for row in after.rows[len(expected.rows):]:
        if (len(row) != 5 or row[0] not in by_title
                or not row[1].strip() or not row[2].strip()):
            return None
        site_key = by_title[row[0]]
        site = old_sites.get(site_key)
        if site is None:
            return None
        baseline, proposed = changes.get(site_key, (site.contacts, site.contacts))
        added = DirectoryContact(role=row[1], name=row[2], phone=row[3],
                                 email=row[4], source=f"report:{profile.key}")
        if added in proposed:
            return None
        changes[site_key] = (baseline, (*proposed, added))
    if not changes:
        return None
    newest = load_directory(profile.contract)
    if newest is None or newest.archived:
        return None
    current_sites = {site.key: site for site in newest.sites}
    for site_key, (old_contacts, _) in changes.items():
        site = current_sites.get(site_key)
        if site is None or site.contacts != old_contacts or not site.active:
            raise library.RevisionConflict(
                "The saved contacts for this site changed. Reload and compare before applying this edit.")
    proposed_sites = tuple(
        replace(site, contacts=changes[site.key][1]) if site.key in changes else site
        for site in newest.sites)
    # Automatic promotion keeps positional row identity (no person is matched
    # by display name), so it is not a reviewed save and does not pass the
    # reviewed-save identity gate; same-name rows stay distinct records here
    # and remain reviewable in directory administration.
    updated = save_directory(
        profile.contract, proposed_sites, expected_revision=newest.revision,
        actor=actor, confirmed=True,
        source_sha256=newest.source_sha256, source_sheet=newest.source_sheet,
        action="report-edit",
        contract_contacts=newest.contract_contacts)
    shared, missing = contact_block(updated, profile.facilities, bindings)
    if missing:
        raise library.LibraryError("Updated contacts no longer match this report's sites.")
    # Preserve report-only notes, approved contact-page artwork and selected
    # design. The generated reference points to this new shared version.
    return replace(after, source="Library", rows=shared.rows,
                   references=shared.references, reviewed_fingerprint="",
                   client_reviewed_fingerprint="")


def apply_defaults(draft):
    """Fill an empty report from saved contacts without overwriting report work.

    The named editor gate matches directory access. Exact unique site matches
    reuse the already reviewed directory; ambiguous sites remain unfilled.
    """
    if not draft.prepared_by.strip():
        return draft
    current = next((b for b in draft.blocks if b.key == "contact_matrix"), None)
    if current and ((current.source in ("Omit", "Replace once") and bool(
                        current.references or current.reviewed_fingerprint
                        or current.client_reviewed_fingerprint))
                    or (current.source == "This month" and any(
                        ref.startswith("directory:") for ref in current.references))
                    or any(ref.startswith("report-directory-undo:") for ref in current.references)
                    or current.text.strip() or current.rows
                    or any(t.rows for t in current.extra_tables)
                    or current.asset_hashes or current.org_nodes):
        # Removing all rows is a deliberate report-only edit when the block
        # retains its exact directory provenance. Do not resurrect people
        # from standing defaults, and never treat an empty report as authority
        # to delete them from the shared directory.
        return draft
    if not any(b.key == "contact_matrix" for s in draft.sections for b in s.blocks):
        return draft
    state = load_directory(draft.profile.contract)
    if not state:
        return draft
    bindings = suggest_contact_bindings(state, draft.profile.facilities)
    block, _ = contact_block(state, draft.profile.facilities, bindings)
    if not block.rows:
        return draft
    try:
        return apply_contacts(draft, replace(block, source="Library"))
    except ValueError:
        # Apply refuses rather than replace report-owned content; a default
        # fill then leaves the report as it is.
        return draft


def refresh_directory_contacts(draft):
    """Refresh an unedited directory-backed working copy, never a saved snapshot.

    Exact historical rows and site links are the evidence that a table is still
    a shared default. Manual edits, missing history, ambiguous memberships and
    retired links are retained rather than guessed or silently overwritten.
    """
    if not draft.prepared_by.strip():
        return draft
    current = next((b for b in draft.blocks if b.key == 'contact_matrix'), None)
    spec = next((b for s in draft.sections if s.included for b in s.blocks
                 if b.key == 'contact_matrix'), None)
    if (current is None or spec is None or current.source == 'Omit'
            or spec.columns != CONTACT_SPEC.columns or current.text.strip()
            or current.extra_tables or current.asset_hashes or current.org_nodes
            or current.ai_written or current.ai_paragraphs or current.pending_library_save):
        return draft
    refs = tuple(r for r in current.references
                 if not r.startswith(('report-period:', 'report-origin:')))
    versions = [re.fullmatch(r'directory:([^:]+):([1-9][0-9]*)', r) for r in refs]
    versions = [m for m in versions if m]
    if len(versions) != 1 or len(versions[0][2]) > 10:
        return draft
    bindings = {}
    for reference in refs:
        match = re.fullmatch(r'directory-site:([^:]+):([^:]+)', reference)
        if match:
            if match[1] in bindings:
                return draft
            bindings[match[1]] = match[2]
        elif reference != versions[0][0]:
            return draft
    try:
        latest = load_directory(draft.profile.contract)
        if (latest is None or latest.revision == int(versions[0][2])
                or library._contract_directory(latest.contract) != versions[0][1]):
            return draft
        previous = load_directory(draft.profile.contract, int(versions[0][2]))
        original, old_missing = contact_block(previous, draft.profile.facilities, bindings)
        if old_missing or original.rows != current.rows or original.references != refs:
            return draft
        replacement, missing = contact_block(latest, draft.profile.facilities, bindings)
        if missing:
            return draft
    except (ValueError, OSError):
        return draft
    try:
        return apply_contacts(draft, replace(replacement, source='Library'))
    except ValueError:
        # A refused Apply keeps the report unchanged, like every check above.
        return draft
