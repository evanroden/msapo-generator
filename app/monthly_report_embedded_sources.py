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
_VML = "{urn:schemas-microsoft-com:vml}"
_OLE = "{urn:schemas-microsoft-com:office:office}"
_RID = "{" + _REL + "}id"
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


def _preview_part(archive, nodes, marker, relations):
    """Accept only the internal picture explicitly owned by this marker."""
    if not 1 <= len(nodes) <= 2 or nodes[-1].tag != _VML + "shape":
        return ""
    shape = nodes[-1]
    if len(nodes) == 2:
        # Word may define the standard picture shape inline in its first object.
        # The definition is not another drawing and cannot refer to any data.
        definition = nodes[0]
        allowed = {_VML + local for local in ("shapetype", "stroke", "formulas", "f", "path")}
        allowed.add(_OLE + "lock")
        if (definition.tag != _VML + "shapetype"
                or definition.get("id") != "_x0000_t75"
                or definition.get(_OLE + "spt") != "75"
                or shape.get("type") != "#_x0000_t75"
                or any(node.tag not in allowed
                       or any(name.startswith("{" + _REL + "}") for name in node.attrib)
                       or (node.text or "").strip() or (node.tail or "").strip()
                       for node in definition.iter())):
            return ""
    if not marker.get("ShapeID") or marker.get("ShapeID") != shape.get("id"):
        return ""
    if len(shape) != 1 or shape[0].tag != _VML + "imagedata" or len(shape[0]):
        return ""
    image = shape[0]
    if set(image.attrib) - {_RID, _OLE + "title"}:
        return ""
    member, kind = relations.get(image.get(_RID, ""), ("", ""))
    if (kind == _REL + "/image" and member.startswith("word/media/")
            and member in archive.NameToInfo):
        return member
    return ""


def standalone_attachment(archive, element, relations, checked, preview_parts):
    """Identify a source-only package paragraph, not a drawing or an OLE wrapper.

    Use the same bounded format check as recovery. Reject any extra run/body
    structure; unresolved mixed content still needs its ordinary review.
    """
    from app.monthly_report_import import W

    if element.tag != W + "p" or element.find(".//" + W + "sectPr") is not None:
        return ""
    runs = [node for node in element if node.tag != W + "pPr"]
    if len(runs) != 1 or runs[0].tag != W + "r":
        return ""
    objects = [node for node in runs[0] if node.tag != W + "rPr"]
    if len(objects) != 1 or objects[0].tag != W + "object":
        return ""
    entries = list(objects[0])
    markers = [node for node in entries if node.tag == _OLE + "OLEObject"]
    if len(markers) != 1 or len(markers[0]) or markers[0].get("Type", "").casefold() != "embed":
        return ""
    marker = markers[0]
    preview = ""
    if len(entries) != 1:
        preview = _preview_part(archive, [node for node in entries if node is not marker],
                                marker, relations)
        if not preview:
            return ""
    identity = marker.get(_RID, "")
    member, kind = relations.get(identity, ("", ""))
    if kind != _REL + "/package" or not member.startswith("word/embeddings/"):
        return ""
    if member in checked:
        if checked[member] and preview:
            preview_parts.add(preview)
        return identity if checked[member] else ""
    if len(checked) >= sources.MAX_SOURCES:
        return ""
    checked[member] = False
    try:
        info = archive.getinfo(member)
        if not 0 < info.file_size <= sources.MAX_FILE_BYTES:
            return ""
        with archive.open(info) as stream:
            raw = stream.read(sources.MAX_FILE_BYTES + 1)
        checked[member] = len(raw) == info.file_size and bool(_suffix(raw))
        if checked[member] and preview:
            preview_parts.add(preview)
        return identity if checked[member] else ""
    except (KeyError, ValueError, OSError, BadZipFile, RuntimeError, XMLSyntaxError, zlib.error):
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
