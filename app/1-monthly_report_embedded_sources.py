"""Passive recovery of intact internally attached Starting Report originals.

Only body object relationships to real package members are candidates.
Pictures, tables, links and compound OLE containers are not original files.
Never execute objects or promote reference prose into report claims.
"""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile
import zlib

from lxml.etree import XMLSyntaxError

from app import monthly_report_import as importer
from app import monthly_report_sources as sources
from app.monthly_report_xml_parser import parse_xml_stream

_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_OBJECT_TAGS = {
    "{urn:schemas-microsoft-com:office:office}OLEObject",
    "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}objectEmbed",
    "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}objectLink",
}
_BODY = "word/document.xml"
_MANUAL = "Upload the original separately in Manage source files; the reference report is unchanged."


def _suffix(raw):
    """Identify raw PDF and macro-free XLSX; ordinary intake validates them."""
    if raw.startswith(b"%PDF-"):
        return ".pdf"
    if not raw.startswith(b"PK\x03\x04"):
        return ""
    with ZipFile(BytesIO(raw)) as archive:
        parts = archive.infolist()
        names = {part.filename for part in parts}
        if (len(parts) > sources.MAX_WORKBOOK_PARTS or len(names) != len(parts)
                or sum(part.file_size for part in parts) > sources.MAX_WORKBOOK_BYTES
                or any(part.file_size > sources.MAX_WORKBOOK_PART_BYTES
                       or part.flag_bits & 1 for part in parts)
                or any(name.startswith("/") or "\\" in name or ".." in name.split("/")
                       or "vbaproject" in name.casefold() for name in names)):
            return ""
        if not {"[Content_Types].xml", "xl/workbook.xml"} <= names:
            return ""
        with archive.open("[Content_Types].xml") as stream:
            types = parse_xml_stream(stream).getroot()
        if any("macroenabled" in node.get("ContentType", "").casefold() for node in types):
            return ""
        if any(node.get("PartName") == "/xl/workbook.xml"
               and node.get("ContentType") ==
               "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
               for node in types):
            return ".xlsx"
    return ""


def _objects(archive):
    relations = importer._relations(archive, _BODY)
    with archive.open(_BODY) as stream:
        document = parse_xml_stream(stream).getroot()
    seen = set()
    for node in document.iter():
        if node.tag not in _OBJECT_TAGS:
            continue
        identity = node.get("{" + _REL + "}id", "")
        if identity in seen:
            continue
        seen.add(identity)
        member, kind = relations.get(identity, ("", ""))
        if (node.tag.endswith("objectLink") or node.get("Type", "").casefold() == "link"
                or kind.rsplit("/", 1)[-1] not in {"package", "oleObject"}
                or not member.startswith("word/embeddings/")):
            yield ""
        else:
            yield member


def _same_report(draft, review):
    analysis = review.get("inferred_source")
    if not isinstance(analysis, dict) or analysis.get("site_relation") != "same":
        return False
    sites = analysis.get("source_sites")
    month = analysis.get("source_period")
    if not isinstance(sites, (list, tuple)) or not isinstance(month, (list, tuple)):
        return False
    if any(not isinstance(site, dict) or type(site.get("key")) is not str for site in sites):
        return False
    return (bool(sites) and {site["key"] for site in sites} ==
            {site.key for site in draft.profile.facilities}
            and tuple(month) == (draft.period.year, draft.period.month)
            and review.get("period") == draft.period.key)


def recover_embedded_sources(draft, path, review):
    """Call inside the confirmed, revision-checked project save.

    The caller has verified profile/site identity, actor and original hash.
    Only the exact target draft's records are eligible for review reuse;
    no catalog-wide search. Publish records with the bootstrap manifest.
    """
    if not _same_report(draft, review):
        return draft, ()
    contents = tuple(sources.SourceContent(source) for source in draft.sources)
    messages = []
    try:
        with importer._package(path) as archive:
            for index, member in enumerate(_objects(archive), 1):
                if index > sources.MAX_SOURCES:
                    messages.append("Additional embedded objects exceed the source count limit. " + _MANUAL)
                    break
                label = "Embedded object " + str(index)
                if member:
                    label += " (" + PurePosixPath(member).name[:120] + ")"
                if not member:
                    messages.append(label + ": linked, missing or unsupported relationship. " + _MANUAL)
                    continue
                try:
                    info = archive.getinfo(member)
                    if not info.file_size or info.file_size > sources.MAX_FILE_BYTES:
                        messages.append(label + ": empty or over the source file limit. " + _MANUAL)
                        continue
                    with archive.open(info) as stream:
                        raw = stream.read(sources.MAX_FILE_BYTES + 1)
                    if len(raw) != info.file_size or len(raw) > sources.MAX_FILE_BYTES:
                        messages.append(label + ": incomplete or over the source file limit. " + _MANUAL)
                        continue
                    suffix = _suffix(raw)
                except (KeyError, ValueError, OSError, BadZipFile, RuntimeError, XMLSyntaxError, zlib.error):
                    messages.append(label + ": original unavailable or unreadable. " + _MANUAL)
                    continue
                if not suffix:
                    messages.append(label + ": unsupported embedded container or file type. " + _MANUAL)
                    continue
                filename = (PurePosixPath(member).stem or "embedded-source")[:100] + suffix
                digest = sha256(raw).hexdigest()
                duplicate = any(item.source.sha256 == digest for item in contents)
                try:
                    contents, notes = sources.ingest_batch(draft.profile, ((filename, raw),), contents)
                except (ValueError, OSError, RuntimeError):
                    messages.append(label + ": source intake was unavailable. " + _MANUAL)
                    del raw
                    continue
                if any(item.source.sha256 == digest for item in contents):
                    messages.append(label + (": matches an existing source; check any missing-file notice."
                                             if duplicate else ": recovered for ordinary source review."))
                else:
                    messages.append(label + ": not admitted by normal source intake. " + _MANUAL)
                messages.extend(notes)
                del raw
    except (ValueError, OSError, BadZipFile, RuntimeError, XMLSyntaxError, zlib.error):
        messages.append("Embedded source inspection could not finish. " + _MANUAL)
    items = review.get("items", ())
    if messages or (isinstance(items, (list, tuple)) and any(
            isinstance(item, dict) and item.get("kind") in ("image", "table") for item in items)):
        messages.append("Rendered pictures and tables in the report are not original attachments. " + _MANUAL)
    return replace(draft, sources=tuple(item.source for item in contents)), tuple(dict.fromkeys(messages))


def object_recovery_summary(path):
    """Count body OLE objects and how many the save can recover.

    Returns (recoverable, total): (0, 0) means the upload has no body OLE
    objects at all. None means the package could not be read safely, so
    callers must keep the existing artwork preservation gate. The member
    checks mirror recover_embedded_sources, so an object exempted from the
    artwork gate here is exactly the one the save admits as a source.
    """
    recoverable = total = 0
    try:
        with importer._package(path) as archive:
            for member in _objects(archive):
                total += 1
                if total > sources.MAX_SOURCES:
                    return (recoverable, total)
                if not member:
                    continue
                try:
                    info = archive.getinfo(member)
                    if not info.file_size or info.file_size > sources.MAX_FILE_BYTES:
                        continue
                    with archive.open(info) as stream:
                        raw = stream.read(sources.MAX_FILE_BYTES + 1)
                    if len(raw) == info.file_size and len(raw) <= sources.MAX_FILE_BYTES and _suffix(raw):
                        recoverable += 1
                except (KeyError, ValueError, OSError, BadZipFile, RuntimeError,
                        XMLSyntaxError, zlib.error):
                    continue
    except (ValueError, OSError, BadZipFile, RuntimeError, XMLSyntaxError, zlib.error):
        return None
    return (recoverable, total)


def review_recovery_summary(path, analysis, profile, period):
    """Recovery summary for the Starting Report review, or None to keep the gate.

    The save recovers objects only for a confirmed same-contract, same-site,
    same-month project (recover_embedded_sources._same_report). Exempting an
    object from the artwork gate under any weaker identity would lose it.
    """
    if (period is None or profile is None
            or getattr(analysis, "site_relation", None) != "same"
            or tuple(getattr(analysis, "source_period", None) or ()) != (period.year, period.month)
            or {site.key for site in getattr(analysis, "source_sites", ())}
               != {facility.key for facility in profile.facilities}):
        return None
    return object_recovery_summary(path)


def object_gate_exempt(item, summary):
    """True when an unread item is a body OLE object whose intact original
    bytes the save recovers into ordinary source review; it is not artwork
    that needs page preservation or a replacement picture."""
    return (bool(summary) and summary[0] == summary[1] > 0
            and item.kind == "unsupported"
            and item.note.startswith(("Embedded or unsupported Word object",
                                      "Embedded object or macro")))
