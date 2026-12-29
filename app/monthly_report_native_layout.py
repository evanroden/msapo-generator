"""Populate an inspected Word layout without rebuilding its page design.

The source is a geometry template, never a source of current report facts. Native
text boxes, section properties and formatting survive, but body payloads are
cleared before current values are written. Unsupported bindings fail explicitly.
"""
from __future__ import annotations

import hashlib
import math
import re
import tempfile
from collections import OrderedDict, defaultdict
from copy import deepcopy
from dataclasses import replace
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from threading import Lock

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.image_open import open_image
from app.monthly_report_capital_replacement import source_read_session
from app.monthly_report_import import (
    _heading,
    _is_native_divider_background,
    _text,
    inspect_docx,
)


def _remove_duplicate_divider_chart_break(chart, body):
    """Remove a redundant page break only at a proven divider/chart boundary."""
    allowed = {qn('w:' + name) for name in ('p', 'pPr', 'r', 'rPr', 'rFonts', 'sz',
               'szCs', 'noProof', 'spacing', 'lang', 'b', 'bCs', 'i', 'iCs', 'color', 'br')}
    preceding = chart.getprevious()
    if preceding is None or preceding.tag != qn('w:p'):
        return
    breaks = list(preceding.iter(qn('w:br')))
    if len(breaks) != 1 or breaks[0].get(qn('w:type')) != 'page':
        return
    if any(n.tag not in allowed or (n.text and n.text.strip()) for n in preceding.iter()):
        return
    cursor = preceding.getprevious()
    while cursor is not None and cursor.tag == qn('w:p'):
        section = cursor.find('./' + qn('w:pPr') + '/' + qn('w:sectPr'))
        if section is not None:
            kind = section.find(qn('w:type'))
            if (kind is None or kind.get(qn('w:val'), 'nextPage') == 'nextPage') and _is_native_divider_background(cursor, _text(cursor)):
                breaks[0].getparent().remove(breaks[0])
            return
        if any(n.tag not in allowed - {qn('w:br')} or (n.text and n.text.strip()) for n in cursor.iter()):
            return
        cursor = cursor.getprevious()


class NativeLayoutError(ValueError):
    """The source layout cannot represent the current content safely."""


_STATIC = {
    "work order status", "pm status", "activity summary", "improvement highlights and pics",
    "rate trend", "thermal services requirements and capacity", "client services calls",
    "equipment performance issues", "issues identified", "training provided",
    "rejected quotes", "pending quotes", "contract asset end of useful life schedule",
}
_DEFAULT_TEXT = {"organization": "contact_matrix", "activity": "activity_summary",
                 "scorecards": "utility_analysis", "mbcx": "mbcx_report",
                 "maintenance": "service_calls", "subcontractors": "subcontractor_matrix",
                 "water": "water_reports", "issues": "equipment_issues",
                 "capital": "capital_renewal", "proposals": "proposals",
                 "training": "training_summary", "rfi": "rfi_matrix",
                 "accounts_receivable": "accounts_receivable_notes"}
_MONTH = re.compile(r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+20\d\d\b", re.IGNORECASE)


def _work_order_table_labels(original, items, section_by_pos):
    """Bind plain annual-table labels to their next physical source table."""
    labels, pending = {}, None
    for position, element in enumerate(original, 1):
        group = items[position]
        if (section_by_pos[position] != "activity"
                or element.tag == qn("w:sectPr")
                or element.find(".//" + qn("w:sectPr")) is not None):
            pending = None
            continue
        text = _text(element).casefold().strip()
        if text in ("work order status", "pm status"):
            # Never retain pictures, fields, alternate branches or uninspected
            # glyphs merely because their extracted words resemble a label.
            formatting = {qn("w:" + name) for name in (
                "p", "pPr", "pStyle", "r", "rPr", "t", "rFonts", "b", "bCs", "i", "iCs",
                "color", "sz", "szCs", "spacing", "ind", "outlineLvl", "jc", "keepNext",
                "keepLines", "contextualSpacing", "caps", "smallCaps", "u", "lang", "noProof")}
            plain = (element.tag == qn("w:p")
                     and all(node.tag in formatting for node in element.iter())
                     and all(child.tag in (qn("w:pPr"), qn("w:r")) for child in element)
                     and all(child.tag in (qn("w:rPr"), qn("w:t"))
                             for run in element.findall(qn("w:r")) for child in run))
            pending = element if plain and any(
                item.kind == "text" and item.suggested_slot == "work_orders" for item in group) else None
        elif element.tag == qn("w:tbl"):
            source_table = next((item for item in group if item.kind == "table"
                                 and item.suggested_slot == "work_orders"), None)
            if pending is not None and source_table is not None:
                labels[element] = (pending, source_table.id)
            pending = None
        elif _heading(text):
            pending = None
    return labels


def _clear_hyperlinks(element):
    """Source click destinations are facts, not reusable text formatting."""
    for link in list(element.iter(qn("w:hyperlink"))):
        parent = link.getparent()
        if parent is not None:
            index = parent.index(link)
            for child in list(link):
                parent.insert(index, child)
                index += 1
            parent.remove(link)
    for tag in (qn("a:hlinkClick"), qn("a:hlinkHover")):
        for link in list(element.iter(tag)):
            link.getparent().remove(link)


def _text_equivalent(node) -> str:
    """Text the importer reads for a non-text run node, or "" if none.

    A non-breaking hyphen and a known Symbol/Wingdings character are imported
    as their Unicode text, so a writer replacing the reviewed value must drop
    the node rather than keep it beside its own text.
    """
    if node.tag == qn("w:noBreakHyphen"):
        return "-"
    if node.tag == qn("w:sym"):
        from app.extracted_text import word_symbol_text
        return word_symbol_text(node.get(qn("w:font"), ""), node.get(qn("w:char"), ""))
    return ""


def _set_text(element, value):
    """Change run payloads while retaining paragraph/run/text-box properties."""
    _clear_hyperlinks(element)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    # The import inspector deliberately normalizes whitespace; it cannot tell
    # whether this payload already has the requested native line breaks. Keep
    # unchanged runs only when their exact text and controls really match.
    current, controls = [], []
    seen_paragraph = raw_controls = False
    for node in element.iter():
        if node.tag == qn("w:p"):
            if seen_paragraph:
                current.append("\n")
            seen_paragraph = True
        elif node.tag == qn("w:t"):
            text = node.text or ""
            current.append(text)
            raw_controls = raw_controls or any(char in text for char in "\r\n\t")
        elif node.getparent() is not None and node.getparent().tag == qn("w:r"):
            if (node.tag == qn("w:cr") or (node.tag == qn("w:br")
                    and node.get(qn("w:type"), "textWrapping") == "textWrapping")):
                current.append("\n")
                controls.append(node)
            elif node.tag in (qn("w:tab"), qn("w:ptab")):
                current.append("\t")
                controls.append(node)
            elif _text_equivalent(node):
                # Import reads these as text (see app.extracted_text); the
                # reviewed value already carries that text, so the node goes.
                current.append(_text_equivalent(node))
                controls.append(node)
    if not raw_controls and "".join(current) == value:
        return
    # Run tabs and wrapping breaks are old text, while paragraph tab stops and
    # page/column breaks belong to the retained native layout.
    for node in controls:
        node.getparent().remove(node)
    texts = list(element.iter(qn("w:t")))
    if not texts:
        paragraph = element if element.tag == qn("w:p") else next(element.iter(qn("w:p")), None)
        if paragraph is None:
            paragraph = OxmlElement("w:p")
            element.append(paragraph)
        run = OxmlElement("w:r")
        paragraph.append(run)
        node = OxmlElement("w:t")
        run.append(node)
        texts = [node]
    groups = {}
    for node in texts:
        branch = next((ancestor for ancestor in node.iterancestors()
                       if ancestor.tag in ("{http://schemas.openxmlformats.org/markup-compatibility/2006}Choice",
                                           "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback")), None)
        groups.setdefault(branch, []).append(node)
    for group in groups.values():
        parts = re.split(r"([\n\t])", value)
        group[0].text = parts[0]
        group[0].set(qn("xml:space"), "preserve")
        previous = group[0]
        for control, text in zip(parts[1::2], parts[2::2]):
            marker = OxmlElement("w:br" if control == "\n" else "w:tab")
            previous.addnext(marker)
            node = OxmlElement("w:t")
            node.text = text
            node.set(qn("xml:space"), "preserve")
            marker.addnext(node)
            previous = node
        for node in group[1:]:
            node.text = ""
    _clear_filled_placeholders(element)


def _clear_filled_placeholders(element):
    """A content control that now holds written text is no longer a prompt.

    Import skips controls flagged w:showingPlcHdr (they show Word's prompt,
    not report text). Once a writer has put the reviewed value inside one,
    the flag must go, or the generated value would be dropped on reimport.
    """
    sdt, content_tag = qn("w:sdt"), qn("w:sdtContent")
    controls = [ancestor for ancestor in element.iterancestors() if ancestor.tag == sdt]
    controls += list(element.iter(sdt))
    for control in controls:
        flag = control.find(f"{qn('w:sdtPr')}/{qn('w:showingPlcHdr')}")
        content = control.find(content_tag)
        if flag is not None and content is not None and any(
                (node.text or "").strip() for node in content.iter(qn("w:t"))):
            flag.getparent().remove(flag)



def _set_reviewed_footer_text(paragraph, value):
    """Replace ordinary footer words without writing into retained field caches."""
    markers = {qn('w:bookmarkStart'), qn('w:bookmarkEnd'), qn('w:proofErr')}
    if any(child.tag not in (qn('w:pPr'), qn('w:r'), qn('w:fldSimple'))
           and not (child.tag in markers and not len(child) and not (child.text or '').strip())
           for child in paragraph):
        return False
    texts, controls, cached, depth = [], [], [], 0
    for node in paragraph.iter():
        if any(parent.tag == qn('w:fldSimple') for parent in node.iterancestors()):
            if node.tag == qn('w:t'):
                cached.append(node)
            continue
        if node.tag == qn('w:fldChar'):
            kind = node.get(qn('w:fldCharType'))
            if kind == 'begin':
                depth += 1
            elif kind == 'end':
                depth -= 1
                if depth < 0:
                    return False
        elif node.tag == qn('w:t') and depth:
            cached.append(node)
        elif (not depth and node.getparent() is not None
              and node.getparent().tag == qn('w:r') and node.getparent().getparent() is paragraph):
            if node.tag == qn('w:t'):
                texts.append(node)
            elif (node.tag in (qn('w:tab'), qn('w:ptab'), qn('w:cr')) or node.tag == qn('w:br')
                  and node.get(qn('w:type'), 'textWrapping') == 'textWrapping'
                  or _text_equivalent(node)):
                controls.append(node)
    if depth or not texts:
        return False
    # The inspector excluded cached field words from the reviewed footer.
    # Retain the counters themselves, but never authorize their old payload.
    for node in cached:
        node.text = ''
    for node in controls:
        node.getparent().remove(node)
    # Reuse the ordinary text writer only on detached literal payload. The
    # original paragraph/run formatting and every field node stay in place.
    payload = OxmlElement('w:r')
    payload.append(OxmlElement('w:t'))
    _set_text(payload, value)
    anchor = texts[0]
    parent, index = anchor.getparent(), anchor.getparent().index(anchor)
    parent.remove(anchor)
    for offset, node in enumerate(list(payload)):
        parent.insert(index + offset, node)
    for node in texts[1:]:
        node.text = ''
    return True


def _remove_unapproved_master_watermark_text(document):
    """A global master cannot lend an old client's VML textpath watermark.

    WordArt/v:textpath 'string' is not a w:t run, so normal paragraph text
    replacement misses it. Clear the source-authored text value while keeping
    the drawing's shape, fill, position and unrelated ENFRA art unchanged.
    """
    watermark_tag = "{urn:schemas-microsoft-com:vml}textpath"
    for part in document.part.package.parts:
        name = str(part.partname)
        if not name.startswith(("/word/header", "/word/footer")) or not hasattr(part, "element"):
            continue
        for node in part.element.iter(watermark_tag):
            node.attrib.pop("string", None)


def _clear_source_drawing_metadata(document):
    """Discard source-only accessibility labels, never current native geometry.

    Drawings, Word table descriptions and source content-control names can
    contain previous-client names/prices without appearing in printed text.
    The current report supplies its own visible cells and captions; source
    aliases/labels have no independent authority to accompany those cells.
    """
    drawing_namespaces = {
        "http://schemas.openxmlformats.org/drawingml/2006/picture",
        "http://schemas.openxmlformats.org/drawingml/2006/main",
        "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
        "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
        "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
    }
    for part in document.part.package.parts:
        if not hasattr(part, "element"):
            continue
        # Iterate a snapshot because stale nonvisual nodes are removed below.
        for node in list(part.element.iter()):
            namespace, _, local = node.tag[1:].partition("}") if node.tag.startswith("{") else ("", "", node.tag)
            if (namespace == "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                    and local in {"tblCaption", "tblDescription", "tag", "alias"}):
                # Do not retain previous-client screen-reader descriptions or
                # content-control bookkeeping in current-client output.
                # Table grid/row/cell formatting and actual text are untouched.
                if node.getparent() is not None:
                    node.getparent().remove(node)
                continue
            if namespace in drawing_namespaces and local in {"docPr", "cNvPr"}:
                node.attrib.pop("descr", None)
                node.attrib.pop("title", None)
                # Keep the required nonvisual name without importing a client's
                # name, file name or old caption. IDs/references stay unchanged.
                if "name" in node.attrib:
                    node.set("name", "Drawing " + node.get("id", ""))
            elif namespace == "urn:schemas-microsoft-com:vml":
                for attr in list(node.attrib):
                    if attr.rsplit("}", 1)[-1] in {"alt", "title"}:
                        del node.attrib[attr]


def _remove_unapproved_header_images(part, approved_digests, approved_occurrences=()):
    """Drop only image-backed old-client header/footer art on a fresh master.

    Pure native rules/rectangles and Word geometry are left intact; approved
    current ENFRA logo bytes, ENFRA's own verified header furniture and
    explicitly preserved native occurrences remain.
    An approved native occurrence does not authorize another use of equal bytes.
    All other image relationships are facts about the imported source, even when
    PNG metadata is not visible on page.
    The package sanitizer prunes dangling image parts after saving.
    """
    from app.monthly_report_static_branding import is_company_artwork_blob
    vml = "{urn:schemas-microsoft-com:vml}imagedata"
    for picture in list(part.element.iter()):
        if picture.tag not in (qn("w:drawing"), qn("w:pict")):
            continue
        images = [(node, node.get(qn("r:embed")) or node.get(qn("r:id")))
                  for node in picture.iter()
                  if node.tag in (qn("a:blip"), vml)]
        images = [(node, identity) for node, identity in images if identity]
        if not images:
            continue  # Pure vector decoration, without client media.
        trusted = True
        for node, identity in images:
            rel = part.rels.get(identity)
            if rel is None or rel.is_external or not hasattr(rel.target_part, "blob"):
                trusted = False
                break
            if (node not in approved_occurrences
                    and hashlib.sha256(rel.target_part.blob).hexdigest() not in approved_digests
                    and not is_company_artwork_blob(rel.target_part.blob)):
                trusted = False
                break
        if not trusted and picture.getparent() is not None:
            picture.getparent().remove(picture)


def _header_image_occurrences(part, inspection, *, elements=None):
    """Bind inspected image IDs to their own header/footer XML occurrence.

    Media parts (and relationship IDs) are reusable: two independent pictures
    can contain exactly the same bytes. Never let a mapping for one occurrence
    authorize replacing every use of that media part.
    """
    name = str(part.partname).lstrip("/")
    by_position = defaultdict(list)
    for item in inspection.items:
        if item.kind == "image" and item.part == name:
            by_position[item.position].append(item)
    vml = "{urn:schemas-microsoft-com:vml}imagedata"
    mc = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"

    def image_identity(identity):
        rel = part.rels.get(identity)
        if rel and not rel.is_external and hasattr(rel.target_part, "blob"):
            return hashlib.sha256(rel.target_part.blob).hexdigest()
        return None

    def logical_pictures(element):
        if element.tag in (qn("a:blip"), vml):
            attr = qn("r:embed") if element.tag == qn("a:blip") else qn("r:id")
            rel = part.rels.get(element.get(attr))
            if rel and not rel.is_external:
                return [[(element, attr, str(rel.target_part.partname).lstrip("/"))]]
            return []
        if element.tag == mc + "AlternateContent":
            selected = next((child for child in element if child.tag == mc + "Choice"), None)
            if selected is None:
                selected = next((child for child in element if child.tag == mc + "Fallback"), None)
            if selected is None:
                raise ValueError("No visible header artwork branch")
            pictures = logical_pictures(selected)
            for branch in element:
                if branch is selected:
                    continue
                alternatives = defaultdict(list)
                for group in logical_pictures(branch):
                    node, attr, _ = group[0]
                    alternatives[image_identity(node.get(attr))].append(group)
                for group in pictures:
                    node, attr, _ = group[0]
                    matches = alternatives[image_identity(node.get(attr))]
                    if not matches:
                        raise ValueError("Header artwork branches have different occurrences")
                    group.extend(matches.pop(0))
                if any(alternatives.values()):
                    raise ValueError("Header artwork branch has additional occurrences")
            return pictures
        return [group for child in element for group in logical_pictures(child)]

    bindings = []
    from app.monthly_report_native_design import equivalent_native_alternatives
    for position, element in enumerate(part.element if elements is None else elements, 1):
        # Validated Choice/Fallback pictures are representations of ONE logical
        # occurrence. Independent equal-byte drawings outside that wrapper are
        # still separate. Update every retained equivalent representation.
        if not equivalent_native_alternatives(element, image_identity):
            continue
        try:
            pictures = logical_pictures(element)
        except ValueError:
            continue  # A selected unresolved occurrence fails explicitly below.
        groups_by_target = defaultdict(list)
        for group in pictures:
            groups_by_target[group[0][2]].append(group)
        items_by_target = defaultdict(list)
        for item in by_position[position]:
            items_by_target[item.image_part].append(item)
        for target, groups in groups_by_target.items():
            source_items = items_by_target[target]
            if len(groups) != len(source_items):
                continue
            bindings.extend((node, attr, item) for group, item in zip(groups, source_items)
                            for node, attr, _ in group)
    return bindings


def _clear_diagrams(element):
    # A diagram may share a drawing canvas with a retained text-box frame.
    # Its relationship payload must still disappear when that content is cleared.
    for diagram in list(element.iter("{http://schemas.openxmlformats.org/drawingml/2006/diagram}relIds")):
        diagram.getparent().remove(diagram)


def _clear_drawings(element):
    """Remove every drawing with its text boxes, not its paragraph or section break."""
    for node in list(element.iter(_MC_ALTERNATE, qn("w:drawing"), qn("w:pict"))):
        node.getparent().remove(node)


def _clear_images(element, *, preserve_decoration=False):
    _clear_diagrams(element)
    # Remove the drawing itself, not its paragraph or section break.
    for node in list(element.iter()):
        if node.tag in (qn("w:drawing"), qn("w:pict")):
            # Pure native rectangles and rules are decoration, not payloads.
            presets = list(node.iter(qn("a:prstGeom")))
            colors = {n.get("val", "").lower() for n in node.iter(qn("a:srgbClr"))}
            shapes = list(node.iter("{urn:schemas-microsoft-com:vml}shape"))
            custom = list(node.iter(qn("a:custGeom")))
            basic = bool(presets) and all(p.get("prst") in {"rect", "line", "parallelogram"} for p in presets)
            basic |= bool(custom) and colors <= {"547e7e", "557f7f", "d5ee4a", "d6ef4b"} and bool(colors) and all(
                len(list(g.iter(qn("a:pt")))) <= 6 and not list(g.iter(qn("a:cubicBezTo")))
                and not list(g.iter(qn("a:quadBezTo"))) and not list(g.iter(qn("a:arcTo"))) for g in custom)
            basic |= bool(shapes) and all(s.get("fillcolor", "").lower() in {"#547e7e", "#557f7f", "#d5ee4a", "#d6ef4b"}
                and re.fullmatch(r"[0-9,mlrxe -]{1,150}", s.get("path", "")) for s in shapes)
            if (preserve_decoration and basic
                    and not any(n.tag in (qn("w:t"), qn("a:t"), qn("a:blip"))
                                or any(k in n.attrib for k in (qn("r:embed"), qn("r:link"), qn("r:id")))
                                for n in node.iter())):
                continue
            # Text-box shapes are layout, not image payloads.
            if any(True for _ in node.iter(qn("w:txbxContent"))):
                for image in list(node.iter()):
                    image.attrib.pop(qn("r:embed"), None)
                    image.attrib.pop(qn("r:link"), None)
                    if image.tag in (qn("a:blip"), "{urn:schemas-microsoft-com:vml}imagedata"):
                        image.getparent().remove(image)
            elif node.getparent() is not None:
                node.getparent().remove(node)


def _contain_replacement_picture(element, data):
    """Keep a current improvement photograph inside its native physical frame.

    The previous asset's crop and aspect are not evidence for the current one.
    Unchanged source pictures never pass through this function.  Do not guess
    geometry for unsupported picture containers or grouped VML art.
    """
    from PIL import Image
    with open_image(BytesIO(data), formats=("JPEG", "PNG")) as image:
        width, height = image.size
        # Reading orientation metadata avoids a second full image decode just to
        # measure a current photograph on Render's memory-constrained instance.
        if image.getexif().get(274, 1) in (5, 6, 7, 8):
            width, height = height, width
    if width <= 0 or height <= 0:
        raise NativeLayoutError("This replacement picture has no usable dimensions.")
    pictures = list(element.iter(qn("pic:pic")))
    for picture in pictures:
        extent = picture.find("./" + qn("pic:spPr") + "/" + qn("a:xfrm") + "/" + qn("a:ext"))
        frame = next((parent for parent in picture.iterancestors()
                      if parent.tag in (qn("wp:anchor"), qn("wp:inline"))), None)
        outer = frame.find(qn("wp:extent")) if frame is not None else None
        if extent is None or outer is None:
            raise NativeLayoutError("The native photo frame cannot be fitted safely. Add this picture to a new photo page.")
        try:
            full_width, full_height = int(outer.get("cx", "0")), int(outer.get("cy", "0"))
        except ValueError as exc:
            raise NativeLayoutError("The native photo frame dimensions are invalid.") from exc
        if min(full_width, full_height) <= 0:
            raise NativeLayoutError("The native photo frame has no usable area.")
        scale = min(full_width / width, full_height / height)
        new_width, new_height = round(width * scale), round(height * scale)
        for node in (outer, extent):
            node.set("cx", str(new_width)); node.set("cy", str(new_height))
        # The physical frame must contain every edge of the current photo.
        # A prior photo's source-rectangle values would crop those edges.
        for crop in list(picture.iter(qn("a:srcRect"))):
            crop.getparent().remove(crop)
    for shape in list(element.iter("{urn:schemas-microsoft-com:vml}shape")):
        images = list(shape.iter("{urn:schemas-microsoft-com:vml}imagedata"))
        if not images:
            continue
        if any(parent.tag == "{urn:schemas-microsoft-com:vml}group" for parent in shape.iterancestors()):
            raise NativeLayoutError("Grouped native photo frames need a reviewed replacement page; their image proportions cannot be assumed.")
        original = shape.get("style", "")
        found = {}
        for axis in ("width", "height"):
            result = re.search(r"(?:(?<=;)|^)\s*" + axis + r"\s*:\s*(\d+(?:\.\d+)?)(in|pt)(?=;|$)", original)
            if result:
                found[axis] = (result, float(result[1]) * (72 if result[2] == "in" else 1))
        if len(found) != 2:
            raise NativeLayoutError("The native photo frame dimensions cannot be fitted safely.")
        scale = min(found["width"][1] / width, found["height"][1] / height)
        target = {"width": width * scale, "height": height * scale}
        # Replace later spans first; VML permits height before width as well.
        for axis, (result, _) in sorted(found.items(), key=lambda item: item[1][0].start(), reverse=True):
            value = target[axis] / (72 if result[2] == "in" else 1)
            replacement = f"{axis}:{value:.6f}{result[2]}"
            original = original[:result.start()] + replacement + original[result.end():]
        shape.set("style", original)
        for image in images:
            for key in ("cropleft", "cropright", "croptop", "cropbottom"):
                image.attrib.pop(key, None)
    if not pictures and not any(True for _ in element.iter("{urn:schemas-microsoft-com:vml}imagedata")):
        raise NativeLayoutError("The native photo replacement lacks a supported image frame.")


def _discardable_picture_anchor(element):
    """Only an already-cleared frame paragraph may lose obsolete layout."""
    if element.tag != qn('w:p') or element.find('.//' + qn('w:sectPr')) is not None:
        return False
    if any((node.text or '').strip() for node in element.iter(qn('w:t'))):
        return False
    allowed = {qn('w:p'), qn('w:pPr'), qn('w:r'), qn('w:rPr'), qn('w:t'), qn('w:br')}
    return all(node.tag in allowed or any(parent.tag in (qn('w:pPr'), qn('w:rPr'))
               for parent in node.iterancestors()) for node in element.iter())


def _replace_image(document, element, data, *, contain=False):
    # Mixed picture/SmartArt paragraphs are cloned as image frames. Updating a
    # raster is not proof that the neighboring source diagram is current.
    _clear_diagrams(element)
    rid, _ = document.part.get_or_add_image(BytesIO(data))
    images = [n for n in element.iter() if n.tag in (qn("a:blip"), "{urn:schemas-microsoft-com:vml}imagedata")]
    if not images:
        raise NativeLayoutError("This section has no native picture frame for its current images.")
    first = images[0]
    old_rid = first.get(qn("r:embed")) or first.get(qn("r:id"))
    for node in images:
        attr = qn("r:embed") if node.tag == qn("a:blip") else qn("r:id")
        if node.get(attr) == old_rid:
            node.set(attr, rid)
            node.attrib.pop(qn("r:link"), None)
        else:
            node.getparent().remove(node)
    # Office image effects may reference the visible image in a14:imgLayer while
    # the standard blip contains a placeholder. Those payloads must update too.
    for node in element.iter():
        if node.get(qn("r:embed")):
            node.set(qn("r:embed"), rid)
        node.attrib.pop(qn("r:link"), None)
    if contain:
        _contain_replacement_picture(element, data)


def _zero_geometry_value(value):
    try:
        number = float(value[:-1] if value.endswith("%") else value)
        return math.isfinite(number) and number == 0
    except (TypeError, ValueError, OverflowError):
        return False


def _ordinary_unchanged_photo_geometry(node):
    if node.tag == qn("a:blip"):
        fill = node.getparent()
        picture = next((ancestor for ancestor in node.iterancestors() if ancestor.tag == qn("pic:pic")), None)
        frame = next((ancestor for ancestor in node.iterancestors()
                      if ancestor.tag in (qn("wp:inline"), qn("wp:anchor"))), None)
        if picture is None or frame is None or fill.tag != qn("pic:blipFill"):
            return False
        properties = picture.find(qn("pic:spPr"))
        transform = properties.find(qn("a:xfrm")) if properties is not None else None
        inner = transform.find(qn("a:ext")) if transform is not None else None
        outer = frame.find(qn("wp:extent"))
        if inner is None or outer is None:
            return False
        preset = properties.find(qn("a:prstGeom"))
        if (properties.find(qn("a:custGeom")) is not None
                or preset is not None and preset.get("prst") != "rect"
                or not _zero_geometry_value(transform.get("rot", "0"))
                or any(transform.get(key, "0") not in ("0", "false", "off") for key in ("flipH", "flipV"))):
            return False
        try:
            dimensions = [float(extent.get(axis, "0")) for extent in (inner, outer) for axis in ("cx", "cy")]
            if not all(math.isfinite(value) and value > 0 for value in dimensions):
                return False
            ratios = (dimensions[0] / dimensions[1], dimensions[2] / dimensions[3])
            if (not all(math.isfinite(value) and value > 0 for value in ratios)
                    or not math.isclose(*ratios, rel_tol=1e-6)):
                return False
        except (TypeError, ValueError, OverflowError):
            return False
        stretch = fill.find(qn("a:stretch"))
        rectangle = stretch.find(qn("a:fillRect")) if stretch is not None else None
        return not (fill.find(qn("a:tile")) is not None
                    or rectangle is not None and any(not _zero_geometry_value(value) for value in rectangle.attrib.values())
                    or any(child.tag.rsplit("}", 1)[-1] == "grpSpPr"
                           and child.find(qn("a:xfrm")) is not None
                           for ancestor in node.iterancestors() for child in ancestor))
    # Other valid VML shape subtypes have not had their effective geometry
    # proved here. Preserve them instead of making the old identity shortcut
    # newly fail or borrowing an enclosing shape's unrelated dimensions.
    shape = node.getparent()
    if shape.tag != "{urn:schemas-microsoft-com:vml}shape" or shape.get("type"):
        return False  # Referenced shapetype geometry has not been proved.
    style = dict((key.strip(), value.strip()) for entry in shape.get("style", "").split(";")
                 if ":" in entry for key, value in [entry.split(":", 1)])
    if any(key != key.casefold() for key in style if key.casefold() in ("width", "height", "rotation", "flip")):
        return False
    dimensions = []
    for axis in ("width", "height"):
        length = re.fullmatch(r"(\d+(?:\.\d*)?|\.\d+)(pt|in|cm|mm|px)", style.get(axis, ""))
        if length is None:
            return False
        points = float(length[1]) * {"pt": 1, "in": 72, "cm": 72 / 2.54, "mm": 72 / 25.4, "px": .75}[length[2]]
        if not math.isfinite(points) or points <= 0:
            return False
        dimensions.append(points)
    ratio = dimensions[0] / dimensions[1]
    if not math.isfinite(ratio) or ratio <= 0:
        return False
    return (not shape.get("path") and not shape.get("flip") and not style.get("flip")
            and _zero_geometry_value(style.get("rotation", shape.get("rotation", "0")))
            and shape.find("{urn:schemas-microsoft-com:vml}skew") is None
            and shape.find("{urn:schemas-microsoft-com:vml}path") is None
            and not any(ancestor.tag == "{urn:schemas-microsoft-com:vml}group"
                        for ancestor in node.iterancestors()))


def _unchanged_photo_geometry_supported(node):
    if not _ordinary_unchanged_photo_geometry(node):
        return False
    # Modern/fallback representations are one logical picture. If any branch
    # is outside the bounded repair, do not recrop another branch in isolation.
    for alternate in node.iterancestors("{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent"):
        if any(not _ordinary_unchanged_photo_geometry(image) for image in alternate.iter()
               if image.tag in (qn("a:blip"), "{urn:schemas-microsoft-com:vml}imagedata")):
            return False
    return True


def _fit_cover_photo(node, image_width, image_height, *, preserve_crop=False):
    """Fit a photo in its frame, retaining valid unchanged source crops.

    For unchanged DrawingML, this repair is deliberately limited to ordinary
    full-frame fills. Group transforms and inset/tiled destination fills need
    their effective geometry proved separately; do not introduce a new crop
    based only on their local picture extent.
    """
    if image_width <= 0 or image_height <= 0:
        raise NativeLayoutError("The cover photograph has no usable dimensions.")
    if preserve_crop and not _unchanged_photo_geometry_supported(node):
        return
    frame = None
    if node.tag == qn("a:blip"):
        for ancestor in node.iterancestors():
            transforms = ancestor.findall(qn("a:xfrm"))
            for child in ancestor:
                if child.tag.rsplit("}", 1)[-1] == "spPr":
                    transforms.extend(child.findall(qn("a:xfrm")))
            ext = next((transform.find(qn("a:ext")) for transform in transforms
                        if transform.find(qn("a:ext")) is not None), None)
            if ext is not None:
                try:
                    frame = (float(ext.get("cx", "0")), float(ext.get("cy", "0")))
                except (TypeError, ValueError, OverflowError) as exc:
                    raise NativeLayoutError("The cover photograph's native frame dimensions are unavailable.") from exc
                break
    else:
        def dimensions(element):
            values = {}
            for key, value, unit in re.findall(r"(?:^|;)\s*(width|height)\s*:\s*([\d.]+)([a-z]*)", element.get("style", "")):
                values[key] = float(value) * {"in": 72, "cm": 72 / 2.54, "mm": 72 / 25.4,
                                              "px": .75}.get(unit, 1)
            return (values.get("width", 0), values.get("height", 0))

        shape = next((ancestor for ancestor in node.iterancestors()
                      if ancestor.tag == "{urn:schemas-microsoft-com:vml}shape"), None)
        if shape is not None:
            width, height = dimensions(shape)
            for group in shape.iterancestors():
                if group.tag != "{urn:schemas-microsoft-com:vml}group":
                    continue
                coordinates = group.get("coordsize", "").split(",")
                group_width, group_height = dimensions(group)
                if len(coordinates) == 2 and all(float(value) > 0 for value in coordinates) and group_width and group_height:
                    width *= group_width / float(coordinates[0])
                    height *= group_height / float(coordinates[1])
            frame = width, height
    if not frame or not all(math.isfinite(value) and value > 0 for value in frame):
        raise NativeLayoutError("The cover photograph's native frame dimensions are unavailable.")
    frame_ratio = frame[0] / frame[1]
    image_ratio = image_width / image_height
    if preserve_crop:
        # Matching bytes prove which photo this is, not that the old Word
        # frame displayed it proportionally. Preserve an intentional source
        # crop only when its remaining pixels actually fit that same frame.
        # This also retains asymmetric crops instead of needlessly recentering.
        try:
            def fraction(value, divisor):
                if value.endswith("%"):
                    return float(value[:-1]) / 100
                if divisor == 1 and value.endswith("f"):
                    return float(value[:-1]) / 65536
                return float(value) / divisor

            if node.tag == qn("a:blip"):
                rectangle = node.getparent().find(qn("a:srcRect"))
                existing = {key: fraction(rectangle.get(key, "0"), 100000)
                            if rectangle is not None else 0 for key in ("l", "t", "r", "b")}
            else:
                existing = {key: fraction(node.get(name, "0"), 1) for key, name in {
                    "l": "cropleft", "r": "cropright", "t": "croptop", "b": "cropbottom"}.items()}
            width = 1 - existing["l"] - existing["r"]
            height = 1 - existing["t"] - existing["b"]
            if (width > 0 and height > 0
                    and all(math.isfinite(value) for value in existing.values())
                    and math.isclose(image_ratio * width / height, frame_ratio, rel_tol=.001)):
                return
        except (TypeError, ValueError, OverflowError):
            pass  # An unusable source crop cannot justify stretching a photo.
    horizontal = max(0, (1 - frame_ratio / image_ratio) / 2)
    vertical = max(0, (1 - image_ratio / frame_ratio) / 2)
    crop = {"l": horizontal, "r": horizontal, "t": vertical, "b": vertical}
    if node.tag == qn("a:blip"):
        fill = node.getparent()
        rectangle = fill.find(qn("a:srcRect"))
        if rectangle is None:
            rectangle = OxmlElement("a:srcRect")
            node.addnext(rectangle)
        for key, value in crop.items():
            rectangle.set(key, str(round(value * 100000)))
    else:
        for key, name in {"l": "cropleft", "r": "cropright", "t": "croptop", "b": "cropbottom"}.items():
            node.set(name, format(crop[key], ".8f"))


_TRACKED = {qn("w:" + name) for name in ("ins", "del", "trPrChange", "tcPrChange", "pPrChange", "rPrChange",
                                          "tblPrExChange", "cellIns", "cellDel", "cellMerge")}


def _skeleton(row):
    """A source row's geometry and formatting only, never its payload.

    Each cell keeps its properties and one paragraph whose first run's
    formatting holds an empty text node. Text, bookmarks, permissions,
    fields, notes and tracked-change authors are not copied (a master
    supplies geometry only).
    """
    row = deepcopy(row)
    for child in list(row):
        if child.tag not in (qn("w:tblPrEx"), qn("w:trPr"), qn("w:tc")):
            row.remove(child)
    for cell in row.findall(qn("w:tc")):
        source = cell.find(qn("w:p"))
        paragraph, run = OxmlElement("w:p"), OxmlElement("w:r")
        if source is not None:
            for kept, owner in ((source.find(qn("w:pPr")), paragraph),
                                (next((r.find(qn("w:rPr")) for r in source.iter(qn("w:r"))), None), run)):
                if kept is not None:
                    owner.append(kept)
        for child in list(cell):
            if child.tag != qn("w:tcPr"):
                cell.remove(child)
        run.append(OxmlElement("w:t"))
        paragraph.append(run)
        cell.append(paragraph)
    for node in [node for node in row.iter() if node.tag in _TRACKED]:
        node.getparent().remove(node)
    return row


def _without_position(row):
    """A row skeleton without Word's conditional-style position markers (first, last, band)."""
    row = _skeleton(row)
    for node in list(row.iter(qn("w:cnfStyle"))):
        node.getparent().remove(node)
    return row


def _plain_row(row):
    """A header skeleton for data: its geometry, without the header's fill or emphasis.

    Direct fills and character styles are removed, and the bold, caps and
    colour a header paragraph style would still apply are overridden on the
    run current text reuses.
    """
    row = _without_position(row)
    for tag in ("w:tblHeader", "w:shd", "w:rStyle", "w:highlight", "w:b", "w:bCs", "w:caps", "w:color"):
        for node in list(row.iter(qn(tag))):
            node.getparent().remove(node)
    for run in row.iter(qn("w:r")):
        properties = run.get_or_add_rPr()
        for name in ("b", "bCs", "caps"):
            getattr(properties, "get_or_add_" + name)().val = False
        properties.get_or_add_color().set(qn("w:val"), "auto")
    return row


def _repeats(row):
    marker = row.find(qn("w:trPr") + "/" + qn("w:tblHeader"))
    return marker is not None and marker.get(qn("w:val"), "1") not in ("0", "false", "off")


def _data_row(element, continuation):
    """The row current data copies: the table's last data row, else a plain header.

    The header is the wider of the first two rows plus any following rows
    marked to repeat as headers, so a two-row header is never taken as data.
    """
    rows = element.findall(qn("w:tr"))
    header = max(rows[:2], key=lambda row: len(row.findall(qn("w:tc"))))
    extent = rows.index(header) + 1
    while extent < len(rows) and _repeats(rows[extent]):
        extent += 1
    if continuation or extent < len(rows):
        return _without_position(rows[-1])
    return _plain_row(header)


def _set_cell_shading(cell, fill):
    """Set or clear a cell's explicit shading fill.

    Emphasized capacity rows carry a clear tint plus bold text; the other
    data rows have any prototype banding cleared so alternating design
    shading can never be mistaken for report-site emphasis.
    """
    props = cell.find(qn("w:tcPr"))
    if props is None:
        if fill is None:
            return
        props = OxmlElement("w:tcPr")
        cell.insert(0, props)
    for existing in props.findall(qn("w:shd")):
        props.remove(existing)
    if fill is not None:
        shading = OxmlElement("w:shd")
        shading.set(qn("w:val"), "clear")
        shading.set(qn("w:color"), "auto")
        shading.set(qn("w:fill"), fill)
        props.append(shading)


EMPHASIS_FILL = "D9E2F3"


def _emphasize_preserved_capacity(element, item, table, removed=()):
    """Style exact, unmerged source rows without rebuilding their geometry."""
    selected = {index for index, cells in table.bold_rows
                if 0 <= index < len(table.rows) and tuple(table.rows[index]) == tuple(cells)}
    if not selected:
        return
    failure = "The source capacity table cannot safely show the selected site's rows. Review its table layout before generating this report."
    native_rows = element.findall(qn("w:tr")) if element.tag == qn("w:tbl") else []
    roles = getattr(item, "table_row_roles", ())
    start = getattr(item, "table_header_row", 0)
    positions = [index for index in range(start, len(item.rows))
                 if index >= len(roles) or roles[index] != "repeated_header"][1:]
    source_width = len(item.rows[start]) if 0 <= start < len(item.rows) else 0
    kept_columns = [index for index in range(source_width) if index not in removed]
    if (len(native_rows) != len(item.rows) or len(positions) != len(table.rows)
            or len(kept_columns) != len(table.columns) or len(set(removed)) != len(removed)
            or any(type(index) is not int or not 0 <= index < source_width for index in removed)):
        raise NativeLayoutError(failure)
    planned = []
    forbidden = {qn("w:drawing"), qn("w:pict"), qn("w:tbl"), qn("w:ins"), qn("w:del"),
                 qn("w:moveFrom"), qn("w:moveTo"), qn("w:rPrChange")}
    for index, position in enumerate(positions):
        row = native_rows[position]
        properties = row.find(qn("w:trPr"))
        if properties is not None and any(properties.find(qn("w:" + name)) is not None
                                          for name in ("gridBefore", "gridAfter")):
            raise NativeLayoutError(failure)
        cells = row.findall(qn("w:tc"))
        if len(cells) != source_width or len(kept_columns) != len(table.rows[index]):
            raise NativeLayoutError(failure)
        for cell in cells:
            props = cell.find(qn("w:tcPr"))
            if (props is not None and any(props.find(qn("w:" + name)) is not None
                                          for name in ("gridSpan", "vMerge"))
                    or any(node.tag in forbidden for node in cell.iter())):
                raise NativeLayoutError(failure)
        retained = [cells[column] for column in kept_columns]
        if any(_text(cell).strip() != str(value).strip()
               for cell, value in zip(retained, table.rows[index])):
            raise NativeLayoutError(failure)
        planned.append((index, retained))
    # Validate every row before touching any formatting. The source original
    # stays immutable, and each style change belongs to its exact saved row.
    from docx.text.run import Run
    for index, cells in planned:
        for cell in cells:
            _set_cell_shading(cell, EMPHASIS_FILL if index in selected else None)
            for run in cell.iter(qn("w:r")):
                Run(run, None).bold = index in selected


def _table(element, columns, rows, *, physical_indices=(), continuation=False, keep_all_rows_intact=False,
           template=None, preserve_band_geometry=False, bold_rows=()):
    """Write current rows into a native table.

    ``template`` is the untouched source table when ``element`` was already
    blanked to its header, so data rows still copy a source data row.

    ``bold_rows`` carries an EmphasizedTable's (data-row index, exact cells)
    emphasis assertions. When any assertion still matches its row, those
    rows render bold and the other data rows render not bold, so the
    emphasis distinguishes them whatever the design prototype carries; with
    no matching assertion the design's own formatting stands untouched.
    """
    emphasized = {index for index, expected in bold_rows
                  if 0 <= index < len(rows) and tuple(rows[index]) == tuple(expected)}
    explicit_header = bool(columns) and not continuation
    native_rows = element.findall(qn("w:tr"))
    if not native_rows:
        raise NativeLayoutError("The source table has no row geometry.")
    header = max(native_rows[:2], key=lambda row: len(row.findall(qn("w:tc"))))
    has_template = template is not None and template.find(qn("w:tr")) is not None
    prototype = _data_row(template if has_template else element, continuation)
    width = len(columns) or max((len(row) for row in rows), default=0)
    if not width or width > 100 or any(len(row) > width for row in rows):
        raise NativeLayoutError("Current table columns do not match its row values.")
    band_rows = template.findall(qn("w:tr")) if preserve_band_geometry and has_template else ()
    if preserve_band_geometry:
        if width != 7 or len(rows) != 7 or len(band_rows) != 8:
            raise NativeLayoutError("The saved work-order band no longer matches its native table.")
        merges = []
        for band_row in band_rows:
            cells = band_row.findall(qn("w:tc"))
            if len(cells) != 7 or any(cell.find("./" + qn("w:tcPr") + "/" + qn("w:" + name)) is not None
                                      for cell in cells for name in ("gridSpan", "hMerge")):
                raise NativeLayoutError("The native work-order band has unsupported merged cells.")
            for cell in cells[1:]:
                if cell.find("./" + qn("w:tcPr") + "/" + qn("w:vMerge")) is not None:
                    raise NativeLayoutError("The native work-order band has unsupported merged cells.")
            merge = cells[0].find("./" + qn("w:tcPr") + "/" + qn("w:vMerge"))
            merges.append(None if merge is None else merge.get(qn("w:val"), "continue"))
        if merges not in ([None] * 8, ["restart", "continue", "continue", "continue",
                                      "restart", "continue", "continue", "continue"]):
            raise NativeLayoutError("The native work-order band has unsupported merged cells.")
    if not columns:
        columns = tuple(_text(cell) for cell in header.findall(qn("w:tc")))
        columns = (columns + ("",) * width)[:width]
    resized = width != len(header.findall(qn("w:tc")))
    grid = element.find(qn("w:tblGrid"))
    total = sum(int(col.get(qn("w:w"), "0")) for col in grid) if grid is not None else 0
    total = total or 9000
    cell_width = max(1, total // width)
    # A fresh master can exclude source pricing columns, but all other native
    # column proportions should survive rather than become equal-width cells.
    widths = ()
    if (physical_indices and grid is not None and len(physical_indices) == width
            and len(grid) > max(physical_indices)):
        original_widths = [max(1, int(col.get(qn("w:w"), "1"))) for col in grid]
        selected = [original_widths[index] for index in physical_indices]
        retained_total = sum(selected)
        widths = tuple(max(1, round(value * total / retained_total)) for value in selected)
    if grid is not None and resized:
        for col in list(grid):
            grid.remove(col)
        for index in range(width):
            col = OxmlElement("w:gridCol")
            col.set(qn("w:w"), str(widths[index] if widths else cell_width))
            grid.append(col)
    for row in native_rows:
        element.remove(row)
    # A numbered source continuation has no header in this physical frame.
    # Its first source row was DATA, not a schema to repeat into the new
    # report. An empty continuation keeps a blank shape, never an old row.
    output_rows = (rows or (("",) * width,)) if continuation else (columns, *rows)
    for index, values in enumerate(output_rows):
        row = (_skeleton(band_rows[index]) if preserve_band_geometry else
               _skeleton(header) if index == 0 and not continuation else deepcopy(prototype))
        cells = row.findall(qn("w:tc"))
        for cell in cells:
            row.remove(cell)
        if physical_indices and len(cells) > max(physical_indices):
            # A full-width source row lends each retained column its own cell,
            # never an excluded price column's formatting.
            cells = [cells[n] for n in physical_indices]
        for column, value in enumerate(tuple(values) + ("",) * (width - len(values))):
            cell = deepcopy(cells[min(column, len(cells) - 1)])
            props = cell.find(qn("w:tcPr"))
            if props is not None:
                for merged in list(props):
                    if merged.tag in ((qn("w:gridSpan"), qn("w:hMerge"), qn("w:noWrap")) if preserve_band_geometry else
                                      (qn("w:gridSpan"), qn("w:vMerge"), qn("w:hMerge"), qn("w:noWrap"))):
                        props.remove(merged)
                size = props.find(qn("w:tcW"))
                if size is not None and (resized or len(cells) != width):
                    size.set(qn("w:w"), str(widths[column] if widths else cell_width))
                    size.set(qn("w:type"), "dxa")
            _clear_images(cell)
            _set_text(cell, "" if value is None else str(value))
            row.append(cell)
        if emphasized:
            # output_rows prepends the header unless this is a continuation,
            # whose every output row is data.
            data_index = index if continuation else index - 1
            if data_index >= 0:
                from docx.text.run import Run
                for cell in row.findall(qn("w:tc")):
                    _set_cell_shading(cell, EMPHASIS_FILL if data_index in emphasized else None)
                    for run in cell.iter(qn("w:r")):
                        Run(run, None).bold = data_index in emphasized
        # Source fixed row heights cannot clip the user's longer current text.
        for height in list(row.iter(qn("w:trHeight"))):
            height.set(qn("w:hRule"), "atLeast")
        element.append(row)
    if explicit_header and rows:
        from app.monthly_report_table_pagination import keep_current_header_with_rows
        keep_current_header_with_rows(element, keep_all_rows_intact=keep_all_rows_intact)
        if preserve_band_geometry:
            # The received/closed bands share vertically merged label cells.
            # Keep this bounded eight-row grid together with its site caption;
            # otherwise Writer can emit an orphan repeated header on the next page.
            band_output = element.findall(qn("w:tr"))
            from docx.text.paragraph import Paragraph
            for index, row in enumerate(band_output):
                for node in row.iter(qn("w:p")):
                    Paragraph(node, None).paragraph_format.keep_with_next = index < len(band_output) - 1


# Contact tables with recognized identity fields can use neutral geometry if
# the pinned design has no native contact table. Values and headings are never
# inferred or reordered; ambiguous/non-contact tables keep the existing guard.
_CONTACT_WEIGHTS = (135, 115, 145, 115, 165)


def _contact_column_weights(columns):
    """Recognize a contact schema without changing the user's column values."""
    if not 2 <= len(columns) <= 12:
        return None
    names = {"name", "contact", "contact name", "contact person", "person", "employee"}
    locations = {"facility", "site", "location", "building", "hospital"}
    roles = {"role", "title", "position", "job title"}
    phones = {"phone", "phone number", "telephone", "telephone number", "mobile", "cell"}
    emails = {"email", "email address", "e mail", "e mail address"}
    normalized = tuple(" ".join(re.findall(r"[a-z0-9]+", str(value).casefold())) for value in columns)
    if not set(normalized) & names or not set(normalized) & (locations | roles | phones | emails):
        return None
    return tuple(145 if value in names else 135 if value in locations else
                 115 if value in roles or value in phones else 165 if value in emails else 120
                 for value in normalized)


def _section_table_width(document, element=None):
    """Usable width in twips for the physical section owning an inserted table."""
    if element is not None:
        node = element.getnext()
        while node is not None:
            properties = (node if node.tag == qn("w:sectPr") else
                          node.find("./" + qn("w:pPr") + "/" + qn("w:sectPr")))
            if properties is not None:
                size, margins = properties.find(qn("w:pgSz")), properties.find(qn("w:pgMar"))
                try:
                    total = int(size.get(qn("w:w"))) - int(margins.get(qn("w:left"))) - int(margins.get(qn("w:right")))
                except (AttributeError, TypeError, ValueError):
                    break
                if 2500 <= total <= 20000:
                    return total
                break
            node = node.getnext()
    try:
        section = document.sections[-1]
        total = int((section.page_width - section.left_margin - section.right_margin) / 635)
    except (AttributeError, IndexError, TypeError, ValueError):
        total = 0
    return total if 2500 <= total <= 20000 else 9360


def _standard_contact_table(total, weights=_CONTACT_WEIGHTS):
    """A plain contact table skeleton with bounded, page-width geometry.

    Geometry and neutral formatting only: ``_table`` writes the current
    header and rows into it exactly as it writes a borrowed source table.
    """
    weight_total = sum(weights)
    widths = [max(1, total * weight // weight_total) for weight in weights]
    widths[widths.index(max(widths))] += total - sum(widths)

    def cell(width, *, header=False):
        tc = OxmlElement("w:tc")
        props = OxmlElement("w:tcPr")
        size = OxmlElement("w:tcW")
        size.set(qn("w:w"), str(width))
        size.set(qn("w:type"), "dxa")
        props.append(size)
        if header:
            shading = OxmlElement("w:shd")
            shading.set(qn("w:val"), "clear")
            shading.set(qn("w:fill"), "D9D9D9")
            props.append(shading)
        tc.append(props)
        paragraph = OxmlElement("w:p")
        run = OxmlElement("w:r")
        if header:
            run_props = OxmlElement("w:rPr")
            run_props.append(OxmlElement("w:b"))
            run.append(run_props)
        run.append(OxmlElement("w:t"))
        paragraph.append(run)
        tc.append(paragraph)
        return tc

    table = OxmlElement("w:tbl")
    props = OxmlElement("w:tblPr")
    table_width = OxmlElement("w:tblW")
    table_width.set(qn("w:w"), str(total))
    table_width.set(qn("w:type"), "dxa")
    props.append(table_width)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        border = OxmlElement("w:" + edge)
        border.set(qn("w:val"), "single")
        border.set(qn("w:sz"), "4")
        border.set(qn("w:space"), "0")
        border.set(qn("w:color"), "auto")
        borders.append(border)
    props.append(borders)
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    props.append(layout)
    table.append(props)
    grid = OxmlElement("w:tblGrid")
    for width in widths:
        column = OxmlElement("w:gridCol")
        column.set(qn("w:w"), str(width))
        grid.append(column)
    table.append(grid)
    header_row = OxmlElement("w:tr")
    header_props = OxmlElement("w:trPr")
    header_props.append(OxmlElement("w:tblHeader"))
    header_row.append(header_props)
    for width in widths:
        header_row.append(cell(width, header=True))
    table.append(header_row)
    data_row = OxmlElement("w:tr")
    for width in widths:
        data_row.append(cell(width))
    table.append(data_row)
    return table


_MC_CHOICE = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Choice"
_MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
_MC_ALTERNATE = "{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent"


def _theme_latin_fonts(document):
    """Major/minor latin typefaces from the package theme, or None."""
    try:
        for part in document.part.package.parts:
            if str(part.partname) == "/word/theme/theme1.xml":
                scheme = part.element.find(".//" + qn("a:fontScheme"))
                fonts = {}
                for key, tag in (("major", "a:majorFont"), ("minor", "a:minorFont")):
                    latin = scheme.find(f"{qn(tag)}/{qn('a:latin')}") if scheme is not None else None
                    fonts[key] = latin.get("typeface") if latin is not None else None
                return fonts
    except (AttributeError, TypeError, ValueError):
        pass
    return None


def _paragraph_style_id(paragraph, styles):
    """Explicit paragraph style, else the default paragraph style."""
    props = paragraph.find(qn("w:pPr"))
    style = props.find(qn("w:pStyle")) if props is not None else None
    if style is not None:
        return style.get(qn("w:val"))
    if styles is not None:
        for node in styles.findall(qn("w:style")):
            if node.get(qn("w:type")) == "paragraph" and node.get(qn("w:default")) in ("1", "true", "on"):
                return node.get(qn("w:styleId"))
    return None


def _style_chain(styles, style_id):
    """Style elements for a style and its basedOn ancestors, nearest first."""
    result, seen = [], set()
    while style_id and style_id not in seen and styles is not None:
        seen.add(style_id)
        style = next((node for node in styles.findall(qn("w:style"))
                      if node.get(qn("w:styleId")) == style_id), None)
        if style is None:
            break
        result.append(style)
        based = style.find(qn("w:basedOn"))
        style_id = based.get(qn("w:val")) if based is not None else None
    return result


def _style_chain_rprs(styles, style_id):
    """rPr elements for a style and its basedOn ancestors, nearest first."""
    return [props for style in _style_chain(styles, style_id)
            if (props := style.find(qn("w:rPr"))) is not None]


def _effective_spacing(paragraph, styles):
    """Paragraph spacing attributes resolved through style inheritance."""
    chain = []
    props = paragraph.find(qn("w:pPr"))
    direct = props.find(qn("w:spacing")) if props is not None else None
    if direct is not None:
        chain.append(direct)
    for style in _style_chain(styles, _paragraph_style_id(paragraph, styles)):
        style_props = style.find(qn("w:pPr"))
        spacing = style_props.find(qn("w:spacing")) if style_props is not None else None
        if spacing is not None:
            chain.append(spacing)
    if styles is not None:
        defaults = styles.find(f"{qn('w:docDefaults')}/{qn('w:pPrDefault')}/{qn('w:pPr')}")
        spacing = defaults.find(qn("w:spacing")) if defaults is not None else None
        if spacing is not None:
            chain.append(spacing)
    resolved = {}
    for name in ("before", "after", "line", "lineRule", "beforeAutospacing", "afterAutospacing"):
        for spacing in chain:
            value = spacing.get(qn("w:" + name))
            if value is not None:
                resolved[name] = value
                break
    return resolved


def _run_metrics(paragraph, run, styles, theme_fonts):
    """Effective typography of a run, or None when it cannot be established.

    Resolution follows Word inheritance: direct run properties, character
    style, paragraph style chain, then document defaults. A size or family
    that no level supplies makes the run unmeasurable.
    """
    chain = []
    direct = run.find(qn("w:rPr"))
    if direct is not None:
        chain.append(direct)
    char_style = direct.find(qn("w:rStyle")) if direct is not None else None
    if char_style is not None:
        chain.extend(_style_chain_rprs(styles, char_style.get(qn("w:val"))))
    para_style_id = _paragraph_style_id(paragraph, styles)
    if para_style_id is not None:
        chain.extend(_style_chain_rprs(styles, para_style_id))
    if styles is not None:
        defaults = styles.find(f"{qn('w:docDefaults')}/{qn('w:rPrDefault')}/{qn('w:rPr')}")
        if defaults is not None:
            chain.append(defaults)

    def first(tag):
        for props in chain:
            node = props.find(qn(tag))
            if node is not None:
                return node
        return None

    def flag(tag):
        node = first(tag)
        return node is not None and node.get(qn("w:val"), "1") not in ("0", "false", "off")

    size_node = first("w:sz")
    try:
        size_hp = int(size_node.get(qn("w:val"))) if size_node is not None else None
    except (TypeError, ValueError):
        size_hp = None
    family = None
    fonts = first("w:rFonts")
    if fonts is not None:
        for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            if fonts.get(qn(attr)):
                family = fonts.get(qn(attr))
                break
        if family is None and theme_fonts:
            for attr in ("w:asciiTheme", "w:hAnsiTheme"):
                theme = fonts.get(qn(attr), "")
                if theme.startswith("major"):
                    family = theme_fonts.get("major")
                elif theme.startswith("minor"):
                    family = theme_fonts.get("minor")
                if family:
                    break
    if size_hp is None or size_hp <= 0 or not family or flag("w:vanish"):
        return None
    spacing_node = first("w:spacing")
    try:
        spacing_pt = int(spacing_node.get(qn("w:val"), "0")) / 20 if spacing_node is not None else 0.0
    except (TypeError, ValueError):
        spacing_pt = 0.0
    scale_node = first("w:w")
    try:
        scale_pct = float(scale_node.get(qn("w:val"), "100")) if scale_node is not None else 100.0
    except (TypeError, ValueError):
        scale_pct = 100.0
    return {"size_hp": size_hp, "family": family, "bold": flag("w:b"),
            "italic": flag("w:i"), "spacing_pt": spacing_pt,
            "scale_pct": scale_pct, "caps": flag("w:caps") or flag("w:smallCaps")}


def _char_widths(text, metrics, size_pt):
    """Per-character advances (kerning preserved via prefix differences)."""
    from app.monthly_report_text_measure import text_width_pt
    display = text.upper() if metrics["caps"] else text
    widths, previous = [], 0.0
    for index in range(len(display)):
        total = text_width_pt(display[:index + 1], metrics["family"], size_pt,
                              metrics["bold"], metrics["italic"],
                              spacing_pt=metrics["spacing_pt"],
                              scale_pct=metrics["scale_pct"])
        if total is None:
            return None
        widths.append(max(0.0, total - previous))
        previous = total
    return widths


def _dxa(node, attr, default):
    try:
        return int(node.get(qn(attr), str(default))) if node is not None else default
    except (TypeError, ValueError):
        return default


def _available_widths(paragraph):
    """(first-line, rest) text widths in points for a paragraph, or None.

    Geometry is read from the paragraph's own container: a text box frame, a
    table cell, or the governing section's page and margins. Anything not
    established from the package returns None so the caller falls back.
    """
    props = paragraph.find(qn("w:pPr"))
    ind = props.find(qn("w:ind")) if props is not None else None
    if ind is not None and any(ind.get(qn("w:" + name)) is not None for name in
                               ("leftChars", "rightChars", "firstLineChars", "hangingChars")):
        return None
    left = _dxa(ind, "w:left", _dxa(ind, "w:start", 0))
    right = _dxa(ind, "w:right", _dxa(ind, "w:end", 0))
    first_line = _dxa(ind, "w:firstLine", 0)
    hanging = _dxa(ind, "w:hanging", 0)

    width_pt = None
    textbox = next((node for node in paragraph.iterancestors()
                    if node.tag == qn("w:txbxContent")), None)
    if textbox is not None:
        frame = next((node for node in textbox.iterancestors()
                      if node.tag in (qn("wp:anchor"), qn("wp:inline"))), None)
        extent = frame.find(qn("wp:extent")) if frame is not None else None
        body_pr = next((node for node in (frame.iter() if frame is not None else ())
                        if node.tag in ("{http://schemas.microsoft.com/office/word/2010/wordprocessingShape}bodyPr", qn("a:bodyPr"))), None)
        if extent is None:
            alternate = next((node for node in textbox.iterancestors()
                              if node.tag == _MC_ALTERNATE), None)
            extent = alternate.find(f".//{qn('wp:extent')}") if alternate is not None else None
            body_pr = next((node for node in (alternate.iter() if alternate is not None else ())
                            if node.tag in ("{http://schemas.microsoft.com/office/word/2010/wordprocessingShape}bodyPr", qn("a:bodyPr"))), None)
        if extent is not None:
            # Group-scaled frames need their transform proved before the
            # outer extent can stand in for the text width.
            for group in (frame.iter(qn("a:grpSpPr")) if frame is not None else ()):
                transform = group.find(qn("a:xfrm"))
                ext = transform.find(qn("a:ext")) if transform is not None else None
                child_ext = transform.find(qn("a:chExt")) if transform is not None else None
                if ext is not None and child_ext is not None and (
                        ext.get("cx") != child_ext.get("cx")
                        or ext.get("cy") != child_ext.get("cy")):
                    return None
            try:
                width_pt = int(extent.get("cx", "0")) / 12700
            except (TypeError, ValueError):
                return None
            inset_left = int(body_pr.get("lIns", "91440")) / 12700 if body_pr is not None else 7.2
            inset_right = int(body_pr.get("rIns", "91440")) / 12700 if body_pr is not None else 7.2
            width_pt -= inset_left + inset_right
        else:
            shape = next((node for node in textbox.iterancestors()
                          if node.tag == "{urn:schemas-microsoft-com:vml}shape"), None)
            style = shape.get("style", "") if shape is not None else ""
            match = re.search(r"(?:^|;)\s*width\s*:\s*(\d+(?:\.\d*)?|\.\d+)(pt|in|cm|mm|px)\s*(?=;|$)", style)
            if match is None:
                return None
            width_pt = float(match[1]) * {"pt": 1, "in": 72, "cm": 72 / 2.54,
                                          "mm": 72 / 25.4, "px": .75}[match[2]] - 14.4
    else:
        cell = next((node for node in paragraph.iterancestors()
                     if node.tag == qn("w:tc")), None)
        if cell is not None:
            cell_props = cell.find(qn("w:tcPr"))
            cell_width = cell_props.find(qn("w:tcW")) if cell_props is not None else None
            if cell_width is not None and cell_width.get(qn("w:type"), "dxa") == "dxa":
                width_pt = _dxa(cell_width, "w:w", 0) / 20
            else:
                table = next((node for node in cell.iterancestors()
                              if node.tag == qn("w:tbl")), None)
                grid = table.find(qn("w:tblGrid")) if table is not None else None
                row = cell.getparent()
                if grid is None or row is None:
                    return None
                index = _dxa(row.find(f"{qn('w:trPr')}/{qn('w:gridBefore')}"), "w:val", 0)
                for sibling in row.findall(qn("w:tc")):
                    if sibling is cell:
                        break
                    index += _dxa(sibling.find(f"{qn('w:tcPr')}/{qn('w:gridSpan')}"), "w:val", 1)
                span = _dxa(cell_props.find(qn("w:gridSpan")) if cell_props is not None else None,
                            "w:val", 1)
                columns = [_dxa(col, "w:w", 0) for col in grid.findall(qn("w:gridCol"))]
                if index + span > len(columns):
                    return None
                width_pt = sum(columns[index:index + span]) / 20
            margins = cell_props.find(qn("w:tcMar")) if cell_props is not None else None
            if margins is None:
                table = next((node for node in cell.iterancestors()
                              if node.tag == qn("w:tbl")), None)
                margins = table.find(f"{qn('w:tblPr')}/{qn('w:tblCellMar')}") if table is not None else None
            for side in ("w:left", "w:right"):
                margin = margins.find(qn(side)) if margins is not None else None
                width_pt -= (_dxa(margin, "w:w", 108) if margin is not None else 108) / 20
        else:
            body = next((node for node in paragraph.iterancestors()
                         if node.tag == qn("w:body")), None)
            if body is None:
                return None
            top = paragraph
            while top.getparent() is not None and top.getparent() is not body:
                top = top.getparent()
            section = None
            children = list(body)
            for child in children[children.index(top):]:
                if child.tag == qn("w:sectPr"):
                    section = child
                    break
                section = child.find(f"{qn('w:pPr')}/{qn('w:sectPr')}")
                if section is not None:
                    break
            if section is None:
                section = body.find(qn("w:sectPr"))
            page = section.find(qn("w:pgSz")) if section is not None else None
            margins = section.find(qn("w:pgMar")) if section is not None else None
            width_pt = (_dxa(page, "w:w", 12240) - _dxa(margins, "w:left", 1440)
                        - _dxa(margins, "w:right", 1440) - _dxa(margins, "w:gutter", 0)) / 20
            columns = section.find(qn("w:cols")) if section is not None else None
            count = _dxa(columns, "w:num", 1)
            if count > 1:
                column_nodes = columns.findall(qn("w:col")) if columns is not None else []
                if column_nodes and columns.get(qn("w:equalWidth"), "1") in ("0", "false", "off"):
                    width_pt = _dxa(column_nodes[0], "w:w", 0) / 20
                else:
                    width_pt = (width_pt - (count - 1) * _dxa(columns, "w:space", 720) / 20) / count
    if width_pt is None or width_pt <= 0:
        return None
    rest = width_pt - (left + right) / 20
    # Hanging and first-line indents are mutually exclusive; hanging wins.
    first = rest + hanging / 20 if hanging else rest - first_line / 20
    if first <= 0 or rest <= 0:
        return None
    return first, rest


def _branch_groups(paragraph):
    """Text nodes grouped by markup-compatibility branch, as _set_text sees them."""
    groups = {}
    for node in paragraph.iter(qn("w:t")):
        nearest = next((ancestor for ancestor in node.iterancestors()
                        if ancestor.tag == qn("w:p")), None)
        if nearest is not paragraph:
            continue
        branch = next((ancestor for ancestor in node.iterancestors()
                       if ancestor.tag in (_MC_CHOICE, _MC_FALLBACK)), None)
        groups.setdefault(branch, []).append(node)
    return groups


def _source_line_budget(paragraph, styles, theme_fonts, widths):
    """Wrapped line count of the source title at its own size, or None."""
    from app.monthly_report_text_measure import wrapped_line_count
    groups = _branch_groups(paragraph)
    if not groups:
        return None
    branch = next((key for key in groups if key is not None and key.tag == _MC_CHOICE),
                  next(iter(groups)))
    text, char_widths = [], []
    for node in groups[branch]:
        run = next((ancestor for ancestor in node.iterancestors()
                    if ancestor.tag == qn("w:r")), None)
        if run is None:
            return None
        metrics = _run_metrics(paragraph, run, styles, theme_fonts)
        if metrics is None:
            return None
        segment = node.text or ""
        measured = _char_widths(segment, metrics, metrics["size_hp"] / 2)
        if measured is None:
            return None
        text.append(segment)
        char_widths.extend(measured)
    joined = "".join(text)
    if not joined.strip():
        return None
    return wrapped_line_count(joined, char_widths, widths[0], widths[1])


def _legacy_title_shrink(paragraph, title):
    """The pre-measurement character-count shrink, kept as the fallback."""
    if len(title) > 22:
        for run in paragraph.findall(qn("w:r")):
            props = run.find(qn("w:rPr"))
            if props is not None:
                for size in props.findall(qn("w:sz")):
                    original_size = int(size.get(qn("w:val"), "48"))
                    size.set(qn("w:val"), str(max(22, int(original_size * min(1, 22 / len(title))))))


def _fit_cover_title(paragraph, source_budget, title, styles, theme_fonts):
    """Shrink a changed cover title only as much as measured glyphs require.

    The chosen size is the largest half-point size whose measured wrapped
    line count does not exceed the source title's. When the size drops,
    paragraph spacing compensates the ascent and below-baseline deltas so the
    title's first baseline and the following text keep their source positions.
    Any quantity that cannot be established from the package (font metrics,
    container width, source line budget) falls back to the legacy
    character-count shrink instead of measuring with wrong inputs.
    """
    from app.monthly_report_text_measure import font_metrics, wrapped_line_count
    widths = _available_widths(paragraph)
    groups = _branch_groups(paragraph)
    # Tab advances depend on tab stops, not glyph metrics; a title carrying
    # one is not measurable here and keeps the legacy behavior.
    if widths is None or source_budget is None or not groups or not title.strip() or "\t" in title:
        _legacy_title_shrink(paragraph, title)
        return
    margin = max(0.5, 0.01 * widths[1])
    fit_widths = (widths[0] - margin, widths[1] - margin)
    if fit_widths[0] <= 0 or fit_widths[1] <= 0:
        _legacy_title_shrink(paragraph, title)
        return
    # Explicit line breaks are author intent: the budget never drops below
    # the number of explicit lines, so only unintended wrapping is repaired.
    budget = max(source_budget, title.count("\n") + 1)
    carrying = []
    for nodes in groups.values():
        run = next((ancestor for ancestor in nodes[0].iterancestors()
                    if ancestor.tag == qn("w:r")), None)
        if run is None:
            _legacy_title_shrink(paragraph, title)
            return
        metrics = _run_metrics(paragraph, run, styles, theme_fonts)
        if metrics is None:
            _legacy_title_shrink(paragraph, title)
            return
        carrying.append((run, metrics))
    factor = 1.0
    fitted_lines = budget
    for branch_index, (_run, metrics) in enumerate(carrying):
        chosen = 22
        chosen_lines = None
        for size_hp in range(metrics["size_hp"], 21, -1):
            char_widths = _char_widths(title, metrics, size_hp / 2)
            if char_widths is None:
                _legacy_title_shrink(paragraph, title)
                return
            lines = wrapped_line_count(title, char_widths, *fit_widths)
            if lines <= budget:
                chosen, chosen_lines = size_hp, lines
                break
            chosen_lines = lines
        if branch_index == 0:
            fitted_lines = chosen_lines
        factor = min(factor, chosen / metrics["size_hp"])
    if factor >= 1.0:
        return
    carrying_runs = {id(run) for run, _metrics in carrying}
    primary_run, primary = carrying[0]
    applied_hp = max(22, int(primary["size_hp"] * factor))
    for run in paragraph.iter(qn("w:r")):
        nearest = next((ancestor for ancestor in run.iterancestors()
                        if ancestor.tag == qn("w:p")), None)
        if nearest is not paragraph:
            continue
        metrics = _run_metrics(paragraph, run, styles, theme_fonts)
        if metrics is None:
            continue
        if id(run) not in carrying_runs and run.find(f"{qn('w:rPr')}/{qn('w:sz')}") is None:
            continue
        props = run.get_or_add_rPr()
        size = props.find(qn("w:sz"))
        if size is None:
            size = OxmlElement("w:sz")
            props.append(size)
        size.set(qn("w:val"), str(max(22, int(metrics["size_hp"] * factor))))
    # Baseline compensation: keep the title's first baseline and the next
    # paragraph's baseline at their source positions despite the smaller font.
    measured = font_metrics(primary["family"], primary["bold"], primary["italic"])
    if measured is None or applied_hp >= primary["size_hp"]:
        return
    ascent_em, line_em = measured
    original_pt, applied_pt = primary["size_hp"] / 2, applied_hp / 2
    props = paragraph.get_or_add_pPr()
    if props.find(qn("w:contextualSpacing")) is not None:
        return  # Same-style spacing suppression would swallow the compensation.
    spacing = props.get_or_add_spacing()
    effective = _effective_spacing(paragraph, styles)
    rule = effective.get("lineRule", "auto")
    if rule == "exact":
        height_original = height_applied = int(effective.get("line", "0")) / 20
    elif rule == "atLeast":
        floor_pt = int(effective.get("line", "0")) / 20
        height_original = max(floor_pt, line_em * original_pt)
        height_applied = max(floor_pt, line_em * applied_pt)
    else:
        multiple = int(effective.get("line", "240")) / 240
        height_original = multiple * line_em * original_pt
        height_applied = multiple * line_em * applied_pt
    ascent_delta = ascent_em * (original_pt - applied_pt)
    # Following-baseline preservation across a possible line-count change:
    # after absorbs the change in (lines * line height - ascent). A negative
    # result cannot be expressed as paragraph spacing, so it clamps at zero
    # and the residual shift stands.
    after_delta = ((source_budget * height_original - ascent_em * original_pt)
                   - (fitted_lines * height_applied - ascent_em * applied_pt))
    if effective.get("beforeAutospacing", "0") not in ("1", "true", "on"):
        spacing.set(qn("w:before"),
                    str(int(effective.get("before", "0")) + round(ascent_delta * 20)))
    if effective.get("afterAutospacing", "0") not in ("1", "true", "on"):
        spacing.set(qn("w:after"),
                    str(max(0, int(effective.get("after", "0")) + round(after_delta * 20))))


def _cover(element, draft, *, preserve_issue_date=False, styles=None, theme_fonts=None):
    paragraphs = list(element.iter(qn("w:p")))
    for paragraph in paragraphs:
        # Nested paragraphs are handled separately; never flatten the outer shape.
        if paragraph.find('.//' + qn('w:txbxContent')) is not None:
            continue
        text = _text(paragraph)
        if not text:
            continue
        if re.search(r"prepared\s+by", text, re.IGNORECASE):
            value = "Prepared by: " + draft.prepared_by
            issued = re.search(r"\s+Date\s*:.*$", text, re.IGNORECASE)
            if issued and preserve_issue_date and not re.search(r"\bDate\s*:", value, re.IGNORECASE):
                value += issued.group()
            _set_text(paragraph, value)
        elif re.match(r"^\s*Date\s*:", text, re.IGNORECASE):
            if not preserve_issue_date:
                _set_text(paragraph, "")
        elif _MONTH.search(text):
            _set_text(paragraph, _MONTH.sub(draft.period.label, text))
        elif (text.strip().upper() not in {"ENFRA", "=", "INSERT IMAGE HERE"}
              and "operations and maintenance" not in text.casefold()
              and "monthly review" not in text.casefold()
              and "confidential" not in text.casefold()
              and "create." not in text.casefold()
              and "section" not in text.casefold()
              and "table of contents" not in text.casefold()):
            changed_title = text != draft.profile.title
            source_budget = None
            if changed_title:
                widths = _available_widths(paragraph)
                if widths is not None:
                    source_budget = _source_line_budget(paragraph, styles, theme_fonts, widths)
            _set_text(paragraph, draft.profile.title)
            if changed_title:
                _fit_cover_title(paragraph, source_budget, draft.profile.title,
                                 styles, theme_fonts)
        elif "INSERT IMAGE" in text.upper():
            _set_text(paragraph, "")


def _native_photo_orientation_proved(node, document_part):
    from PIL import Image, UnidentifiedImageError

    representations = [node]
    for alternate in node.iterancestors("{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent"):
        representations.extend(image for image in alternate.iter()
                               if image.tag in (qn("a:blip"), "{urn:schemas-microsoft-com:vml}imagedata"))
    for image in set(representations):
        rid = image.get(qn("r:embed")) or image.get(qn("r:id"))
        relation = document_part.rels.get(rid)
        if relation is None or relation.is_external:
            return False
        try:
            with open_image(BytesIO(relation.target_part.blob), formats=("PNG", "JPEG", "GIF", "TIFF", "BMP", "WEBP", "WMF")) as source:
                if source.getexif().get(274, 1) != 1:
                    return False
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
            return False
    return True


def _contain_cover_logo(node, image_width, image_height, document_part, *, preserve_crop=False, defer=False):
    """Fit one proved logo occurrence without stretching or changing its pixels.

    Preserve already-proportional source crops. Unsupported transforms remain
    untouched rather than borrowing an enclosing text box's dimensions. The
    same conservative geometry/orientation boundary as cover photos applies.
    """
    if (not _unchanged_photo_geometry_supported(node)
            or not _native_photo_orientation_proved(node, document_part)
            or image_width <= 0 or image_height <= 0):
        return
    if node.tag == qn("a:blip"):
        shared_frame = next(p for p in node.iterancestors() if p.tag in (qn("wp:inline"), qn("wp:anchor")))
        peers = [p for p in shared_frame.iter(qn("a:blip"))
                 if next((a for a in p.iterancestors() if a.tag in (qn("wp:inline"), qn("wp:anchor"))), None) is shared_frame]
        crops = set()
        for peer in peers:
            crop = peer.getparent().find(qn("a:srcRect"))
            crops.add(tuple(crop.get(k, "0") if crop is not None else "0" for k in ("l", "t", "r", "b")))
        if len(crops) > 1:
            # Different source crops sharing one outer frame cannot each be
            # contained independently without invalidating the other's crop.
            return
    if node.tag == qn("a:blip"):
        picture = next(node.iterancestors(qn("pic:pic")))
        inner = picture.find("./" + qn("pic:spPr") + "/" + qn("a:xfrm") + "/" + qn("a:ext"))
        frame = next(p for p in picture.iterancestors() if p.tag in (qn("wp:inline"), qn("wp:anchor")))
        outer = frame.find(qn("wp:extent"))
        width, height = float(outer.get("cx")), float(outer.get("cy"))
        rectangle = node.getparent().find(qn("a:srcRect"))
        crop = {key: rectangle.get(key, "0") if rectangle is not None else "0" for key in ("l", "t", "r", "b")}
        divisor = 100000
    else:
        shape = node.getparent()
        style = shape.get("style", "")
        lengths = {}
        for axis in ("width", "height"):
            matches = list(re.finditer(r"(?:^|;)\s*" + axis + r"\s*:\s*(\d+(?:\.\d*)?|\.\d+)(pt|in|cm|mm|px)\s*(?=;|$)", style))
            match = matches[-1] if matches else None
            if match is None:
                return
            factor = {"pt": 1, "in": 72, "cm": 72 / 2.54, "mm": 72 / 25.4, "px": .75}[match[2]]
            lengths[axis] = (match, factor, float(match[1]) * factor)
        width, height = lengths["width"][2], lengths["height"][2]
        crop = {key: node.get(name, "0") for key, name in {
            "l": "cropleft", "r": "cropright", "t": "croptop", "b": "cropbottom"}.items()}
        divisor = 1
    ratio = image_width / image_height
    if not math.isfinite(ratio) or ratio <= 0:
        return
    if preserve_crop:
        try:
            def fraction(value):
                if value.endswith("%"):
                    return float(value[:-1]) / 100
                if divisor == 1 and value.endswith("f"):
                    return float(value[:-1]) / 65536
                return float(value) / divisor
            values = {key: fraction(value) for key, value in crop.items()}
            remaining_width = 1 - values["l"] - values["r"]
            remaining_height = 1 - values["t"] - values["b"]
            if (all(math.isfinite(v) for v in values.values()) and min(remaining_width, remaining_height) > 0
                    and math.isclose(ratio * remaining_width / remaining_height, width / height, rel_tol=.001)):
                return
        except (ValueError, TypeError, OverflowError):
            pass
    scale = min(width / image_width, height / image_height)
    new_width, new_height = image_width * scale, image_height * scale
    if not all(math.isfinite(v) and v > 0 for v in (new_width, new_height)):
        return
    def apply():
        if node.tag == qn("a:blip"):
            if min(round(new_width), round(new_height)) <= 0:
                return
            for extent in (inner, outer):
                extent.set("cx", str(round(new_width))); extent.set("cy", str(round(new_height)))
            if rectangle is not None:
                rectangle.getparent().remove(rectangle)
        else:
            new_style = style
            for axis, target in (("width", new_width), ("height", new_height)):
                units = {"pt": 1, "in": 72, "cm": 72 / 2.54, "mm": 72 / 25.4, "px": .75}
                new_style = re.sub(r"(?P<prefix>(?:^|;)\s*" + axis + r"\s*:\s*)(\d+(?:\.\d*)?|\.\d+)(pt|in|cm|mm|px)\s*(?=;|$)",
                               lambda m: m["prefix"] + f"{target / units[m[3]]:.8f}" + m[3], new_style)
            shape.set("style", new_style)
            for key in ("cropleft", "cropright", "croptop", "cropbottom"):
                node.attrib.pop(key, None)
    if defer:
        return apply
    apply()


def _contain_unchanged_cover_logo(node, source_path, item, document_part, *, defer=False):
    width, height = item.image_width, item.image_height
    if width <= 0 or height <= 0:
        from app.monthly_report_import import read_import_image
        image = read_import_image(Path(source_path), item, line_art=True)
        width, height = image.width, image.height
    return _contain_cover_logo(node, width, height, document_part, preserve_crop=True, defer=defer)


def _fit_unchanged_cover_photo(node, source_path, item, document_part):
    # Native renderers need not honor EXIF the same way as gallery
    # normalization. Without proving their display axes, retain all original
    # representations/crops rather than fitting one against the wrong axes.
    if (not _unchanged_photo_geometry_supported(node)
            or not _native_photo_orientation_proved(node, document_part)):
        return
    width, height = item.image_width, item.image_height
    if width <= 0 or height <= 0:
        from app.monthly_report_import import read_import_image
        normalized = read_import_image(Path(source_path), item, line_art=False)
        width, height = normalized.width, normalized.height
    _fit_cover_photo(node, width, height, preserve_crop=True)


@lru_cache(maxsize=128)
def _source_image_digest(source_path, source_digest, item, line_art, preserve_transparency=None):
    # The verified immutable source hash is part of this bounded cache key.
    from app.monthly_report_import import read_import_image
    options = {} if preserve_transparency is None else {"preserve_transparency": preserve_transparency}
    normalized = read_import_image(Path(source_path), item, line_art=line_art, **options)
    return hashlib.sha256(normalized.data).hexdigest() + "." + normalized.extension


# Source-view renders read images from a disposable rendition path, so the
# path cannot be a cache key. The verified content identity (original,
# rendition and receipt hashes) plus a hash of the item and options fully
# determine the normalized image, so repeat previews reuse the digest. Only
# hashes are kept: never the path or the source item.
_VIEW_DIGESTS = OrderedDict()
_VIEW_DIGESTS_LOCK = Lock()
_VIEW_DIGESTS_SIZE = 512


def clear_view_image_digests():
    with _VIEW_DIGESTS_LOCK:
        _VIEW_DIGESTS.clear()


def _view_image_digest(source_path, source_digest, item, line_art, preserve_transparency=None):
    key = (source_digest, hashlib.sha256(repr(item).encode()).hexdigest(), bool(line_art),
           preserve_transparency)
    with _VIEW_DIGESTS_LOCK:
        hit = _VIEW_DIGESTS.get(key)
        if hit is not None:
            _VIEW_DIGESTS.move_to_end(key)
            return hit
    digest = _source_image_digest.__wrapped__(source_path, source_digest, item, line_art,
                                              preserve_transparency)
    with _VIEW_DIGESTS_LOCK:
        _VIEW_DIGESTS[key] = digest
        while len(_VIEW_DIGESTS) > _VIEW_DIGESTS_SIZE:
            _VIEW_DIGESTS.popitem(last=False)
    return digest


def _unchanged_blocks(draft, inspection, source_path, *, section_key=None, source_view=None, image_digest=None):
    """Prove source facts were explicitly supplied unchanged in current inputs."""
    from app.monthly_report_operational_source import original_reference, cache_identity
    image_digest = image_digest or _source_image_digest
    by_id = {item.id: item for item in inspection.items}
    by_reference = {original_reference(inspection, item, source_view): item for item in inspection.items}
    image_cache_identity = cache_identity(inspection, source_view)
    specs = {spec.key: spec for section in draft.sections for spec in section.blocks}
    destinations = {spec.key: section.key for section in draft.sections for spec in section.blocks}
    candidates, owners = {}, {}
    for block in draft.blocks:
        if (block.source == "Omit" or block.org_nodes or block.key not in destinations
                or (section_key is not None and destinations[block.key] != section_key)):
            continue
        identities = tuple(dict.fromkeys(by_reference[ref].id for ref in block.references if ref in by_reference))
        selected = [by_id[identity] for identity in identities]
        if not selected or any(item.kind == "unsupported" for item in selected):
            continue
        if block.key in destinations and any(item.part == "word/document.xml" and item.section
                                             and item.section != destinations[block.key] for item in selected):
            continue
        text = "\n\n".join(item.text.strip() for item in selected if item.kind == "text")
        if block.text.strip() != text.strip():
            continue
        tables = [item for item in selected if item.kind == "table"]
        actual_tables = []
        if block.rows:
            spec = specs.get(block.key)
            actual_tables.append((tuple(column.title for column in spec.columns) if spec else (), block.rows))
        actual_tables.extend((table.columns, table.rows) for table in block.extra_tables)
        expected_tables = []
        from app.monthly_report_sections import table_without_prices
        for item in tables:
            table, removed = table_without_prices(item)
            if removed or table is None:
                expected_tables = None
                break
            # Import supplies display names for blank/duplicate headers. Those
            # labels do not require changing the source's actual table geometry.
            expected_tables.append((table.columns, table.rows))
        original_tables = [(item.rows[0], item.rows[1:]) for item in tables]
        if expected_tables is None or actual_tables not in (expected_tables, original_tables):
            continue
        expected_images = []
        for item in selected:
            if item.kind != "image":
                continue
            reference = image_digest(str(source_path), image_cache_identity, item,
                                             block.key not in ("cover_photo", "improvements"))
            if reference not in expected_images:
                expected_images.append(reference)
        if tuple(expected_images) != block.asset_hashes:
            continue
        expected_captions = tuple(item.text for item in selected if item.kind == "image")
        current_captions = tuple(block.asset_captions) + ("",) * max(0, len(expected_captions) - len(block.asset_captions))
        if current_captions != expected_captions:
            continue
        candidates[block.key] = set(identities)
        for identity in identities:
            owners[identity] = block.key
    by_position = defaultdict(list)
    for item in inspection.items:
        if item.part == "word/document.xml":
            by_position[item.position].append(item)
    # A native paragraph can contain several independently mapped payloads. Keep
    # it only when all are present, never because just one picture matched.
    changed = True
    while changed:
        changed = False
        supported = set().union(*candidates.values()) if candidates else set()
        for key, identities in list(candidates.items()):
            valid = True
            for identity in identities:
                item = by_id[identity]
                if item.part != "word/document.xml":
                    continue
                for neighbor in by_position[item.position]:
                    if ((neighbor.kind in ("text", "table", "image") and neighbor.id not in supported)
                            or neighbor.note.startswith("Unmapped native SmartArt")):
                        valid = False
            if not valid:
                del candidates[key]
                changed = True
    return candidates


def _patch_current_table_cells(element, source_item, expected, current):
    """Apply same-shape current cell edits without rebuilding mixed picture cells."""
    old_values = (expected.columns, *expected.rows)
    new_values = (current.columns, *current.rows)
    native_rows = element.findall(qn("w:tr"))
    if len(old_values) != len(new_values) or len(native_rows) != len(old_values):
        return False
    changes = []
    for row_index, (row, old, new) in enumerate(zip(native_rows, old_values, new_values)):
        if len(old) != len(new):
            return False
        before = row.find("./" + qn("w:trPr") + "/" + qn("w:gridBefore"))
        column = int(before.get(qn("w:val"), "0")) if before is not None else 0
        addressed = set()
        for cell in row.findall(qn("w:tc")):
            span = cell.find("./" + qn("w:tcPr") + "/" + qn("w:gridSpan"))
            width = int(span.get(qn("w:val"), "1")) if span is not None else 1
            if column >= len(old) or _text(cell) != source_item.rows[row_index][column]:
                return False
            addressed.add(column)
            if old[column] != new[column]:
                changes.append((cell, new[column]))
            column += width
        # A value cannot be written into a skipped/merged continuation column.
        if any(a != b and index not in addressed for index, (a, b) in enumerate(zip(old, new))):
            return False
    for cell, value in changes:
        _set_text(cell, value)
    return True


def _patch_capital_review_labels(element, source_item, expected, previous, current):
    """Add only projected review suffixes to an exact retained source table.

    Never patch a changed source table, merged cell, price-filtered table, or a
    complex text cell. Those cases use normal rendering and its redactions.
    """
    from app.monthly_report_capital_replacement import REVIEW_LABEL, _columns

    roles = _columns(previous.columns, ("asset", "year"))
    if (roles is None or (previous.columns, previous.rows) != (expected.columns, expected.rows)
            or current.columns != previous.columns or len(current.rows) != len(previous.rows)
            or any(len(row) != len(previous.columns) for row in (*previous.rows, *current.rows))):
        return False
    native_rows = element.findall(qn("w:tr"))
    if len(native_rows) != len(previous.rows) + 1 or len(source_item.rows) != len(native_rows):
        return False
    changes = []
    forbidden = tuple(qn("w:" + name) for name in
                      ("hyperlink", "drawing", "object", "pict", "tab", "br", "cr", "fldChar", "instrText"))
    for row_index, row in enumerate(native_rows):
        cells = row.findall(qn("w:tc"))
        if (len(cells) != len(previous.columns) or len(source_item.rows[row_index]) != len(cells)
                or row.find("./" + qn("w:trPr") + "/" + qn("w:gridBefore")) is not None):
            return False
        for column, cell in enumerate(cells):
            if (cell.find("./" + qn("w:tcPr") + "/" + qn("w:gridSpan")) is not None
                    or cell.find("./" + qn("w:tcPr") + "/" + qn("w:vMerge")) is not None
                    or _text(cell) != source_item.rows[row_index][column]):
                return False
            if not row_index:
                continue
            old, new = previous.rows[row_index - 1][column], current.rows[row_index - 1][column]
            if old == new:
                continue
            if column != roles["year"] or not isinstance(old, str) or new != old + REVIEW_LABEL:
                return False
            nodes = list(cell.iter(qn("w:t")))
            if (len(nodes) != 1 or nodes[0].text != old
                    or any(next(cell.iter(tag), None) is not None for tag in forbidden)):
                return False
            changes.append(nodes[0])
    if not changes:
        return False
    for node in changes:
        node.text += REVIEW_LABEL
    return True


@source_read_session()
def build_native_docx(draft, source_path, *, asset_loader=None, section_key=None, master=False, source_view=None) -> bytes:
    """Discover saved source authority; every public operation revalidates it."""
    from app.monthly_report_source_view_runtime import render_operation
    from app.monthly_report_text_cleanup import clean_draft
    from app.monthly_report_asset_site_scope import scope_asset_tables_to_report
    from app.monthly_report_capital_replacement import verify_originals as verify_capital_sources
    draft, _ = clean_draft(draft)
    draft = scope_asset_tables_to_report(draft)
    from app.monthly_report_followups import without_pending_proposal_pictures
    draft = without_pending_proposal_pictures(draft)
    scope = draft if section_key is None else replace(draft, sections=tuple(
        replace(section, included=section.included and section.key == section_key)
        for section in draft.sections))
    verify_capital_sources(scope)
    with render_operation(draft, source_view, source_path=source_path, section_key=section_key) as operation:
        result = _build_verified_native_docx(draft, source_path, asset_loader=asset_loader,
                                             section_key=section_key, master=master, operation=operation)
    verify_capital_sources(scope)
    return result


def _build_verified_native_docx(draft, source_path, *, asset_loader=None, section_key=None,
                                 master=False, operation):
    source_view, native_art = operation.view, operation.native_art
    if source_view is None:
        original_path = Path(source_path)
        if master:
            from app.monthly_report_designs import is_master, render_source_for
            # Direct synthetic/native callers may supply an uninstalled source.
            # Only explicitly pinned installed masters select a normalized copy.
            if is_master(draft.profile):
                source_path = render_source_for(draft.profile)
        return _build_native_docx(draft, source_path, asset_loader=asset_loader,
                                  section_key=section_key, master=master, original_path=original_path)
    if master:
        raise NativeLayoutError("Experimental native source views do not support master or foreign-branding reuse.")
    from app.monthly_report_operational_source import rendition_file
    header_scope = None
    utility_prune = None
    emission_proofs = []
    active_source_sections = set()
    decoration_receipts = []
    def observe_regions(body, pages):
        from app.monthly_report_native_art_scope import source_emission_proof
        emission_proofs.append(source_emission_proof(header_scope, body, pages))
        from app.monthly_report_native_utility_intro import decoration_receipt
        decoration_receipts.append(decoration_receipt(header_scope, body, pages))
        for node in pages.live | pages.support | pages.headings:
            region = pages.owner.get(node)
            if region is not None:
                active_source_sections.add(pages.source_word_sections[region])
    if native_art is not None:
        from app.monthly_report_native_art_scope import expected_header_scope, source_emission_proof
        header_scope = expected_header_scope(source_view, section_key, omitted_sections=draft.omitted_sections)
        from app.monthly_report_native_organization_prune import plan_native_unused_sections
        utility_prune = plan_native_unused_sections(Path(source_path), source_view, draft, header_scope)
    with rendition_file(source_view) as derivative:
        result = _build_native_docx(draft, derivative, asset_loader=asset_loader, section_key=section_key,
                                    master=master, source_view=source_view, original_path=Path(source_path),
                                    source_section_plan=header_scope.source_plan if header_scope else None,
                                    source_header_scope=header_scope,
                                    source_region_observer=observe_regions if header_scope else None)
    if native_art is not None:
        from app.monthly_report_pdf_image_budget import release_transient_word_memory
        release_transient_word_memory()
        from app.monthly_report_native_art_review import verify_native_art_output
        if len(emission_proofs) != 1:
            raise NativeLayoutError("Native source-region emission proof is unavailable.")
        verify_native_art_output(result, native_art, source_scope=header_scope,
                                 emission_proof=emission_proofs[0])
        if utility_prune is not None:
            result, reduced_scope, reduced_proof = utility_prune.apply(
                result, emission_proofs[0], active_source_sections,
                decoration_receipt=decoration_receipts[0])
            verify_native_art_output(result, native_art, source_scope=reduced_scope,
                                     emission_proof=reduced_proof)
    return result


def _master_shapes_for_rendition(inspection, *, original_path=None):
    """Match detached master tables to the *original* immutable pinned identity.

    A master is seeded from the original report. A normalized working copy has
    a different package hash even when every native table is untouched. Match
    complete geometry and safe schema before mapping physical cells to original
    references; never infer a table by ordinal alone.
    """
    from app.monthly_report_master_tables import from_inspection

    shapes = from_inspection(inspection)
    if original_path is None:
        return shapes
    originals = from_inspection(inspect_docx(Path(original_path)))

    def identity(shape):
        return (shape.position, shape.slot, shape.columns, shape.indices,
                shape.physical_width, shape.continuation,
                shape.band_site_index, shape.band_category)

    if tuple(map(identity, originals)) != tuple(map(identity, shapes)):
        raise NativeLayoutError(
            "The compatible master working copy changed native table geometry "
            "or safe column schema. The original was preserved; inspect the master.")
    from dataclasses import replace
    return tuple(replace(working, reference=original.reference)
                 for working, original in zip(shapes, originals))


def _build_native_docx(draft, source_path, *, asset_loader=None, section_key=None, master=False,
                       source_view=None, original_path=None, source_section_plan=None, source_region_observer=None, source_header_scope=None) -> bytes:
    """Render current values into source geometry, or raise a visible mapping error.

    ``section_key`` selects the actual logical section's contiguous native range;
    ``cover`` selects its preface. Word's section count is not used as a page map.
    """
    # Source and asset authority was checked on the original draft by the
    # enclosing render operation. Labels are added only to this layout view.
    from app.monthly_report_capital_replacement import label_carried_timings_for_output
    original_draft = draft
    draft = label_carried_timings_for_output(draft)
    from app.monthly_report_native_package import passive_docx

    source_path = Path(source_path)
    inspection = source_view.rendition_inspection if source_view is not None else inspect_docx(source_path)
    from app.monthly_report_operational_source import original_reference, cache_identity
    image_cache_identity = cache_identity(inspection, source_view)
    # Experimental operation-local cache; never retain source-view paths/items
    # across requests. Legacy source cache behavior remains unchanged.
    image_digest = (_source_image_digest if source_view is None else _view_image_digest)
    source_digest = source_view.original_inspection.sha256 if source_view is not None else inspection.sha256
    original_path = original_path or source_path
    source_ref = lambda item: original_reference(inspection, item, source_view)
    def image_matches(item, role, hashes):
        if role not in ("brand_logo", "client_logo"):
            return image_digest(str(source_path), image_cache_identity, item, role != "cover_photo") in hashes
        # Current explicit logo mapping preserves transparency; older saved
        # assets used the source suggestion's policy. Both fingerprints prove
        # this exact source artwork, not a visually guessed brand identity.
        return (image_digest(str(source_path), image_cache_identity, item, True, True) in hashes
                or image_digest(str(source_path), image_cache_identity, item, True) in hashes)

    source_ref_by_id = {item.id: source_ref(item) for item in inspection.items}
    if any(item.note.startswith("Alternate Word representations") for item in inspection.items):
        raise NativeLayoutError(
            "The native source contains unresolved modern/legacy Word artwork. "
            "A screenshot or replacement asset cannot approve a hidden alternate representation. "
            "Correct the affected source drawing before building this native report.")
    if master:
        original_master = Path(original_path) if Path(original_path) != source_path else None
        master_shapes = _master_shapes_for_rendition(
            inspection, original_path=original_master)
        master_by_position = {shape.position: shape for shape in master_shapes}
    else:
        master_by_position = {}
    unchanged = _unchanged_blocks(draft, inspection, source_path, section_key=section_key, source_view=source_view, image_digest=image_digest)
    unchanged_items = set().union(*unchanged.values()) if unchanged else set()
    # Editing one imported table must not rebuild its unchanged neighboring
    # tables (which may have different geometry and span several pages).
    from app.monthly_report_sections import table_without_prices
    reference_prefix = f"docx:{source_digest}:"
    cover_periods = {match.group().casefold() for title in inspection.title_candidates
                     for match in _MONTH.finditer(re.split(r"\bDate\s*:", title, flags=re.IGNORECASE)[0])}
    cover_names = {re.sub(r"[^a-z0-9]+", " ", title.casefold()).strip()
                   for title in inspection.title_candidates}
    source_preparers = {re.split(r"\s+Date\s*:", re.sub(r"^\s*Prepared\s+by\s*:\s*", "", title,
                        flags=re.IGNORECASE), flags=re.IGNORECASE)[0].strip()
                        for title in inspection.title_candidates if re.match(r"^\s*Prepared\s+by\s*:", title, re.IGNORECASE)}
    current_preparer = re.split(r"\s+Date\s*:", draft.prepared_by, flags=re.IGNORECASE)[0].strip()
    preserve_issue_date = (not master and cover_periods == {draft.period.label.casefold()}
        and re.sub(r"[^a-z0-9]+", " ", draft.profile.title.casefold()).strip() in cover_names
        and current_preparer in source_preparers
        and any(ref.startswith(reference_prefix) for block in draft.blocks for ref in block.references))
    native_tables = {source_ref(item): item for item in inspection.items
                     if item.kind == "table" and item.part == "word/document.xml"}
    document = Document(BytesIO(source_view.rendition_bytes if source_view is not None else passive_docx(source_path)))
    from app.monthly_report_native_empty_contacts import redundant_contact_headers
    suppressed_contact_refs, unused_contact_roots = redundant_contact_headers(
        draft, native_tables, list(document.element.body), source_path, source_digest=source_digest,
        operative_styles=document.styles.element)
    preserved_table_refs = set()
    redacted_table_columns = {}
    supplied_tables_by_position = {}
    retained_mixed_cells = set()
    mixed_price_headers = set()
    capital_review_nodes = []
    original_tables = {(block.key, table.reference): table for block in original_draft.blocks
                       for table in block.extra_tables}
    reference_owners = defaultdict(int)
    for block in original_draft.blocks:
        for table in block.extra_tables:
            reference_owners[table.reference] += 1
    destinations = {spec.key: section.key for section in draft.sections for spec in section.blocks}
    for block in draft.blocks:
        if block.source == "Omit":
            continue
        for table in block.extra_tables:
            if block.key == "contact_matrix" and table.reference in suppressed_contact_refs:
                continue
            item = native_tables.get(table.reference)
            if item is not None and item.section == destinations.get(block.key):
                expected, removed = table_without_prices(item)
                previous = original_tables.get((block.key, table.reference))
                if (expected is not None and not removed and previous is not None
                        and block.key in ("capital_renewal", "end_of_life")
                        and reference_owners[table.reference] == 1
                        and section_key in (None, "capital")
                        and "capital" not in draft.omitted_sections
                        and any(section.key == "capital" and section.included for section in draft.sections)
                        and 0 < item.position <= len(document.element.body)):
                    neighbors = [other for other in inspection.items
                                 if other.part == item.part and other.position == item.position]
                    element = document.element.body[item.position - 1]
                    if (all(other.kind == "table" for other in neighbors) and element.tag == qn("w:tbl")
                            and _patch_capital_review_labels(element, item, expected, previous, table)):
                        preserved_table_refs.add(table.reference)
                        unchanged_items.add(item.id)
                        capital_review_nodes.append((element, element.xml))
                        continue
                if expected is not None and (table.columns, table.rows) == (expected.columns, expected.rows):
                    neighbors = [other for other in inspection.items
                                 if other.part == item.part and other.position == item.position]
                    if all(other.kind == "table" for other in neighbors):
                        if block.key == "thermal_capacity" and getattr(table, "bold_rows", ()):
                            if not 1 <= item.position <= len(document.element.body):
                                raise NativeLayoutError("The source capacity table cannot safely show the selected site's rows. Review its table layout before generating this report.")
                            _emphasize_preserved_capacity(document.element.body[item.position - 1], item, table, removed)
                        preserved_table_refs.add(table.reference)
                        unchanged_items.add(item.id)
                        if removed:
                            redacted_table_columns[item.position] = removed
                            supplied_tables_by_position[item.position] = table
    # Keep independently supplied unchanged text runs even when a neighboring
    # table has an intentionally excluded pricing column.
    preserved_text = {}
    for block in draft.blocks:
        if block.source == "Omit" or block.key not in destinations:
            continue
        selected = [item for item in inspection.items if item.kind == "text"
                    and (item.section == destinations[block.key] or item.note == "Native divider artwork")
                    and (item.note != "Native table title" or item.id in unchanged_items)
                    and source_ref(item) in block.references]
        expected = "\n\n".join(item.text.strip() for item in selected)
        if selected and block.text.strip() == expected.strip():
            preserved_text[block.key] = selected
            unchanged_items.update(item.id for item in selected)
    # Current images can be unchanged even when another table in their block
    # was edited. Prove the complete selected image sequence independently.
    image_proofs = {}
    for block in draft.blocks:
        if block.source == "Omit" or block.org_nodes or block.key not in destinations:
            continue
        selected_images = [item for item in inspection.items if item.kind == "image"
                           and item.part == "word/document.xml"
                           and (item.section == destinations[block.key] or item.note == "Native divider artwork")
                           and source_ref(item) in block.references]
        image_values = [(item, image_digest(str(source_path), image_cache_identity, item,
                        block.key not in ("cover_photo", "improvements"))) for item in selected_images]
        expected_assets = tuple(dict.fromkeys(value for _, value in image_values))
        expected_captions = tuple(item.text for item in selected_images)
        captions = tuple(block.asset_captions) + ("",) * max(0, len(expected_captions) - len(block.asset_captions))
        if image_values and block.asset_hashes == expected_assets and captions == expected_captions:
            image_proofs.update({item.id: (block.key, value) for item, value in image_values})
            unchanged_items.update(item.id for item, _ in image_values)
    retained_images = defaultdict(set)
    from app.monthly_report_native_empty_capital import raw_priority_prototypes, matches_priority_prototype
    raw_priority_nodes = raw_priority_prototypes(Path(original_path)) if any(
        b.key == "end_of_life" and b.source != "Omit" and any(t.rows for t in b.extra_tables)
        for b in draft.blocks) else {}
    exact_client_nodes, preserved_contents_nodes = set(), set()
    source_node_items = {node:item for node, attr, item in _header_image_occurrences(
        document.part, inspection, elements=document.element.body)}
    if source_view is not None:
        from lxml import etree
        from app.monthly_report_compatibility_view import _path_node
        from app.monthly_report_operational_source import receipt_record
        root = document.element
        for record in receipt_record(source_view)["resolutions"]:
            found = [_path_node(root, record["selected_picture_path"])]
            if len(found) != 1 or found[0].tag != qn("a:blip"):
                raise NativeLayoutError("The resolved native picture occurrence cannot be bound safely.")
            original_item = next(i for i in source_view.original_inspection.items if i.id == record["original_item_id"])
            if original_item.word_section == 1:
                exact_client_nodes.add(found[0])
            elif original_item.word_section == 2:
                preserved_contents_nodes.add(found[0])
            else:
                raise NativeLayoutError("A rendition resolution is outside native cover/contents scope.")
    # Bind a closed, empty geometry panel before source caption metadata is
    # removed. Its caption is only a selector and is not carried into output.
    from app.monthly_report_layout_divider_panels import layout_only_divider_panel
    master_divider_panels = {node for node in document.element.body
                             if master and layout_only_divider_panel(node)}
    _clear_source_drawing_metadata(document)
    if master:
        _remove_unapproved_master_watermark_text(document)
    body = document.element.body
    original = list(body)
    # A native divider is an inspected output occurrence, not a media hash.
    # Capture proven roots before body cleanup; shared/adjacent source pictures
    # remain untouched. Retain the scorecard seam cleanup added on main.
    divider_positions = {item.position for item in inspection.items
                         if item.kind == "image" and item.part == "word/document.xml"
                         and item.note == "Native divider artwork"
                         and 0 < item.position <= len(original)}
    divider_photo_roots = [node for index, node in enumerate(original, 1)
                           if index in divider_positions
                           and _is_native_divider_background(node, _text(node))]
    scorecard_dividers = [original[item.position - 1] for item in inspection.items
                          if item.kind == "image" and item.section == "scorecards"
                          and item.part == "word/document.xml" and item.note == "Native divider artwork"
                          and 0 < item.position <= len(original)
                          and _is_native_divider_background(original[item.position - 1], _text(original[item.position - 1]))]
    # A merged technical cell may cross a removed price column. Preserve its
    # geometry only when its text is explicitly present in the supplied filtered
    # table. A cell beginning in a removed column is redacted in full.
    from app.monthly_report_content_policy import contains_price
    for position, excluded in list(redacted_table_columns.items()):
        mixed = False
        supplied = supplied_tables_by_position[position]
        source_item = next(item for item in native_tables.values() if item.position == position)
        kept_columns = [i for i in range(len(source_item.rows[0])) if i not in excluded]
        for row_index, row in enumerate(original[position - 1].findall(qn("w:tr"))):
            before = row.find("./" + qn("w:trPr") + "/" + qn("w:gridBefore"))
            column = int(before.get(qn("w:val"), "0")) if before is not None else 0
            for cell in row.findall(qn("w:tc")):
                span = cell.find("./" + qn("w:tcPr") + "/" + qn("w:gridSpan"))
                width = int(span.get(qn("w:val"), "1")) if span is not None else 1
                covered = set(range(column, column + width))
                if covered.intersection(excluded) and covered.difference(excluded) and _text(cell) and column not in excluded:
                    current_row = supplied.columns if row_index == 0 else supplied.rows[row_index - 1]
                    current_column = kept_columns.index(column) if column in kept_columns else -1
                    value = _text(cell)
                    from app.monthly_report_content_policy import logical_table_columns
                    logical_headers = logical_table_columns(source_item.rows[0])
                    if (row_index == 0 and column == 0 and width == len(logical_headers)
                            and logical_headers != tuple(source_item.rows[0])
                            and tuple(logical_headers[i] for i in kept_columns) == supplied.columns):
                        retained_mixed_cells.add((position, row_index, column))
                        mixed_price_headers.add((position, row_index, column))
                    elif (current_column >= 0 and current_column < len(current_row)
                            and current_row[current_column] == (value.strip() if row_index == 0 else value)
                            and not contains_price(value)):
                        retained_mixed_cells.add((position, row_index, column))
                    else:
                        mixed = True
                column += width
        if mixed:
            del redacted_table_columns[position]
            for reference, item in native_tables.items():
                if item.position == position:
                    preserved_table_refs.discard(reference)
                    unchanged_items.discard(item.id)
    inplace_table_positions = set()
    # Mixed technical tables retain their exact source anchor, grid, rows and
    # cell artwork only when every neighboring payload is explicitly current.
    # Bind by source reference, never by the ordinal of the remaining tables.
    for block in draft.blocks:
        if block.source == "Omit" or block.key not in destinations:
            continue
        for current in block.extra_tables:
            source_item = native_tables.get(current.reference)
            if source_item is None or source_item.section != destinations[block.key]:
                continue
            neighbors = [item for item in inspection.items
                         if item.part == source_item.part and item.position == source_item.position]
            if not any(item.kind == "image" for item in neighbors):
                continue
            if any(item.kind == "text" and item.id not in unchanged_items for item in neighbors):
                continue
            expected, removed = table_without_prices(source_item)
            if expected is None or removed:
                continue
            element = original[source_item.position - 1]
            if element.tag != qn("w:tbl") or not _patch_current_table_cells(element, source_item, expected, current):
                continue
            unchanged_items.add(source_item.id)
            preserved_table_refs.add(current.reference)
            inplace_table_positions.add(source_item.position)
    # Word inherits each header/footer kind independently. Materialize those
    # references before slicing so a section preview retains its page chrome.
    inherited = {}
    first_word_end = None
    for position, element in enumerate(original, 1):
        properties = element if element.tag == qn("w:sectPr") else element.find(".//" + qn("w:sectPr"))
        if properties is None:
            continue
        if first_word_end is None:
            first_word_end = position
        present = {}
        for node in properties:
            if node.tag in (qn("w:headerReference"), qn("w:footerReference")):
                present[(node.tag, node.get(qn("w:type"), "default"))] = node
        for key, node in inherited.items():
            if section_key and key not in present:
                properties.insert(0, deepcopy(node))
        inherited.update({key: deepcopy(node) for key, node in present.items()})
    items = defaultdict(list)
    for item in inspection.items:
        if item.part == "word/document.xml":
            items[item.position].append(item)
    section_by_pos, section, headings = {}, "cover", set()
    blocks = {block.key: block for block in draft.blocks}
    preview_cover_end = first_word_end or len(original)
    if section_key == "cover":
        # An explicitly selected cover photograph may occupy the immediately
        # adjoining, picture-only Word section. Keep that verified panel in the
        # cover preview, but never broaden the preview to later report content.
        from app.monthly_report_start_import import cover_photo_candidates
        photo = blocks.get("cover_photo")
        if photo is not None and photo.source != "Omit" and photo.asset_hashes:
            selected_panels = [
                item for item in cover_photo_candidates(inspection.items)
                if item.position > preview_cover_end
                and source_ref(item) in photo.references
                and image_matches(item, "cover_photo", photo.asset_hashes)
            ]
            if selected_panels:
                last_selected = max(item.position for item in selected_panels)
                preview_cover_end = next(
                    (position for position, element in enumerate(original, 1)
                     if position >= last_selected
                     and (element.tag == qn("w:sectPr")
                          or element.find(".//" + qn("w:sectPr")) is not None)),
                    len(original))
    supplied_notes = {item.note: item for item in inspection.items
                      if item.note.startswith(("footnote:", "endnote:")) and item.text.strip()
                      and any(block.source != "Omit" and source_ref(item) in block.references
                              and item.text.strip() in block.text for block in draft.blocks)}
    source_titles = {title.casefold().strip() for title in inspection.title_candidates
                     if len(title) < 70 and not _MONTH.search(title)
                     and not re.search(r"prepared|section|enfra|monthly|maintenance|insert|confidential|contents", title, re.IGNORECASE)}
    current_columns = {spec.key: tuple(column.title for column in spec.columns)
                       for section in draft.sections for spec in section.blocks}

    brand = blocks.get("brand_logo")
    cover_roles = {}
    unchanged_master_brand = unchanged_client_brand = False
    if source_view is None:
        cover_roles = {}
        cover_items = [item for item in inspection.items if item.kind == "image"
                       and item.part == "word/document.xml"
                       and (not item.section or item.position <= (first_word_end or len(original)))]
        first_cover_images = [item for item in cover_items
                              if item.position <= (first_word_end or len(original))]
        primary_brand = next((item.image_part for item in first_cover_images
                              if item.image_height and item.image_width / item.image_height > 4), None)
        photo_candidates = [item for item in first_cover_images if item.image_part != primary_brand
                            and item.image_width >= 256 and item.image_height >= 256]
        primary_photo = max(photo_candidates, key=lambda item: item.image_width * item.image_height,
                            default=None)
        # Explicit import destinations are authoritative. Aspect ratio cannot tell
        # a wide hospital logo from ENFRA branding or a landscape hospital photo.
        for item in cover_items:
            for role in ("brand_logo", "client_logo", "cover_photo"):
                block = blocks.get(role)
                if block and source_ref(item) in block.references:
                    cover_roles[item.image_part] = role
                    break
        from app.monthly_report_static_branding import is_approved_company_slogan
        for item in cover_items:
            if item.image_part in cover_roles:
                continue
            # This verified company-only wordmark on the contents page is *not*
            # a second current client's logo. Source-asset identity, not aspect
            # ratio or position, establishes this narrow static-design exception.
            if is_approved_company_slogan(original_path, source_digest, item):
                cover_roles[item.image_part] = "company_slogan"
                continue
            for role in ("brand_logo", "client_logo", "cover_photo"):
                block = blocks.get(role)
                if block and block.asset_hashes and image_matches(item, role, block.asset_hashes):
                    cover_roles[item.image_part] = role
                    break
            if item.image_part not in cover_roles and item.image_height:
                ratio = item.image_width / item.image_height
                if master:
                    cover_roles[item.image_part] = ("brand_logo" if item.image_part == primary_brand else
                                                    "cover_photo" if primary_photo and item.image_part == primary_photo.image_part else
                                                    "client_logo")
                else:
                    cover_roles[item.image_part] = "brand_logo" if ratio > 4 else "client_logo" if ratio > 2 else "cover_photo"

        def unchanged_cover(role):
            block = blocks.get(role)
            return bool(block and block.source != "Omit" and block.asset_hashes and any(
                cover_roles.get(item.image_part) == role
                and image_matches(item, role, block.asset_hashes)
                for item in cover_items))

        unchanged_master_brand = unchanged_cover("brand_logo")
        unchanged_client_brand = unchanged_cover("client_logo")

    emitted_cover_images = set()
    current_client_logo_nodes = set()

    def cover_images(element, group):
        roles = cover_roles
        logo_replacements = []
        for node in list(element.iter()):
            if node.tag not in (qn("a:blip"), "{urn:schemas-microsoft-com:vml}imagedata"):
                continue
            attr = qn("r:embed") if node.tag == qn("a:blip") else qn("r:id")
            rid = node.get(attr)
            rel = document.part.rels.get(rid)
            target = str(rel.target_part.partname).lstrip("/") if rel and not rel.is_external else ""
            if source_view is not None:
                source_item = source_node_items.get(node)
                if source_item is None:
                    raise NativeLayoutError("Native cover artwork has no exact source occurrence binding.")
                reference = source_ref(source_item)
                explicit = {block.key for block in draft.blocks if reference in block.references
                            and block.key in ("brand_logo", "client_logo", "cover_photo")}
                if len(explicit) > 1 or (node in exact_client_nodes and explicit - {"client_logo"}):
                    raise NativeLayoutError("Conflicting exact native cover image destinations.")
                role = next(iter(explicit)) if explicit else "client_logo" if node in exact_client_nodes else ""
                block = blocks.get(role)
                if node in preserved_contents_nodes and not explicit:
                    continue  # Exact resolved occurrence, same-profile scope verified at entry.
                if not role:
                    continue  # Existing supported artwork is retained, never guessed by shape/hash.
                if block is None:
                    raise NativeLayoutError("The proved native client slot has no current artwork decision.")
                if block.source == "Omit":
                    node.getparent().remove(node)
                    continue
                if not block.asset_hashes:
                    raise NativeLayoutError("The exact native image replacement has no saved artwork.")
                if role == "client_logo":
                    current_client_logo_nodes.add(node)
                if image_matches(source_item, role, block.asset_hashes):
                    if role == "cover_photo":
                        _fit_unchanged_cover_photo(node, source_path, source_item, document.part)
                    elif role in ("brand_logo", "client_logo"):
                        logo_replacements.append(_contain_unchanged_cover_logo(node, source_path, source_item, document.part, defer=True))
                    continue
                if asset_loader is None:
                    raise NativeLayoutError("Cover images require the saved asset resolver.")
                new_rid, image = document.part.get_or_add_image(BytesIO(asset_loader(block.asset_hashes[0])))
                node.set(attr, new_rid)
                if role == "cover_photo":
                    _fit_cover_photo(node, image.px_width, image.px_height)
                elif role in ("brand_logo", "client_logo"):
                    logo_replacements.append((node, image.px_width, image.px_height))
                continue
            occurrence = source_node_items.get(node)
            # Source identity, not another photo's media role, owns the selected
            # frame. Count it as emitted to avoid a second insertion below.
            photo = blocks.get("cover_photo")
            if photo and photo.source != "Omit" and photo.asset_hashes and occurrence is not None:
                reference = source_ref(occurrence)
                explicit = {block.key for block in draft.blocks if reference in block.references}
                if (explicit == {"cover_photo"}
                        and image_digest(str(source_path), image_cache_identity, occurrence, False) in photo.asset_hashes):
                    _fit_unchanged_cover_photo(node, source_path, occurrence, document.part)
                    retained_images["cover_photo"].add(photo.asset_hashes[0])
                    emitted_cover_images.add(photo.asset_hashes[0])
                    continue
            if occurrence is not None:
                reference = source_ref(occurrence)
                mapped_roles = {block.key for block in draft.blocks if reference in block.references}
                if len(mapped_roles) == 1 and next(iter(mapped_roles)) in ("brand_logo", "client_logo"):
                    logo_role = next(iter(mapped_roles))
                    logo = blocks[logo_role]
                    if (logo.source != "Omit" and logo.asset_hashes
                            and image_matches(occurrence, logo_role, logo.asset_hashes)):
                        if logo_role == "client_logo":
                            current_client_logo_nodes.add(node)
                        logo_replacements.append(_contain_unchanged_cover_logo(node, source_path, occurrence, document.part, defer=True))
                        continue
            # Explicit roles belong to occurrences, not shared relationship bytes.
            # A replacement must not overwrite an unselected same-media sibling.
            exact_roles = ({b.key for b in draft.blocks if source_ref(occurrence) in b.references}
                           if occurrence is not None else set())
            selected_logo_media = any(
                item.image_part == target and any(source_ref(item) in b.references
                    for b in draft.blocks if b.key in ("brand_logo", "client_logo"))
                for item in cover_items)
            cover_slots = {"brand_logo", "client_logo", "cover_photo"}
            if len(exact_roles) > 1 or (selected_logo_media and not exact_roles & cover_slots):
                continue
            role = next(iter(exact_roles)) if len(exact_roles) == 1 and exact_roles <= cover_slots else roles.get(target)
            if role == "company_slogan":
                continue  # Reviewed, immutable company furniture; never a client mark.
            chosen_photo = blocks.get("cover_photo")
            if (role == "cover_photo" and not exact_roles and chosen_photo is not None
                    and any(source_ref(item) in chosen_photo.references
                            for item in cover_items if item is not occurrence)):
                continue  # The operator chose another exact occurrence; this one keeps its artwork.
            block = blocks.get(role)
            if block and block.source != "Omit" and block.asset_hashes:
                if role == "client_logo" and ("client_logo" in exact_roles or
                        occurrence is not None and image_matches(occurrence, role, block.asset_hashes)):
                    current_client_logo_nodes.add(node)
                if ((role == "client_logo" and unchanged_client_brand)
                        or (role == "brand_logo" and unchanged_master_brand)):
                    continue
                supplied = next((item for item in group if item.kind == "image" and item.image_part == target), None)
                if supplied is not None and image_matches(supplied, role, block.asset_hashes):
                    if role == "cover_photo":
                        emitted_cover_images.add(block.asset_hashes[0])
                    continue  # Unselected/unproved occurrences retain their original geometry.
                if asset_loader is None:
                    raise NativeLayoutError("Cover images require the saved asset resolver.")
                new_rid, image = document.part.get_or_add_image(BytesIO(asset_loader(block.asset_hashes[0])))
                node.set(attr, new_rid)
                if role == "client_logo":
                    current_client_logo_nodes.add(node)
                for layer in node.iter():
                    if layer.get(qn("r:embed")):
                        layer.set(qn("r:embed"), new_rid)
                    layer.attrib.pop(qn("r:link"), None)
                if role == "cover_photo":
                    _fit_cover_photo(node, image.px_width, image.px_height)
                    emitted_cover_images.add(block.asset_hashes[0])
                elif role in ("brand_logo", "client_logo"):
                    # The existing replacement path has already authorized
                    # these bytes; catalog defaults need proportional fit too.
                    logo_replacements.append((node, image.px_width, image.px_height))
            elif role != "brand_logo" and (master or block is not None):
                # A global master must never lend another client's logo/photo.
                node.getparent().remove(node)

        # All alternate representations must have their final relationships
        # before orientation/atomic geometry guards inspect their peers.
        plans = [(_contain_cover_logo(*entry, document.part, defer=True) if isinstance(entry, tuple) else entry)
                 for entry in logo_replacements]
        for plan in plans:
            if plan is not None:
                plan()

    if source_section_plan is not None:
        # This exact immutable-source plan also derives expected header closure
        # before rendering. Do not re-guess selection after changing payloads.
        section_by_pos = dict(source_section_plan.section_by_position)
        headings = set(source_section_plan.headings)
        if first_word_end != source_section_plan.first_word_end:
            raise NativeLayoutError("Native source section boundaries changed before rendering.")
    else:
        titled = set()
        for position, element in enumerate(original, 1):
            group = items[position]
            detected = next((i.section for i in group if i.section), "")
            if detected:
                section = detected
            section_by_pos[position] = section
            if (any(i.note == "Native divider artwork" for i in group)
                    and _is_native_divider_background(element, _text(element))):
                headings.add(position)
            if any(i.note == "Native section heading" or
                   (i.kind == "text" and not i.suggested_slot and _heading(i.text)) for i in group):
                headings.add(position)
                titled.add(position)
        # Divider artwork is sometimes anchored before its heading, in a separate
        # paragraph (even dozens of empty paragraphs earlier in the same Word section).
        for heading_position in sorted(headings):
            for position in range(heading_position - 1, 0, -1):
                element = original[position - 1]
                if element.find(".//" + qn("w:sectPr")) is not None:
                    break
                background = _is_native_divider_background(element, _text(element))
                if background and position in titled and section_by_pos[position] != section_by_pos[heading_position]:
                    break  # Another section's title is on this artwork.
                if background:
                    headings.add(position)
                    for previous in range(position, heading_position):
                        section_by_pos[previous] = section_by_pos[heading_position]
                    break
    # Explicit, empty layout-only divider panels may accompany a proved
    # master section heading. Do not promote authored report tables or
    # rely on color alone. Only the immediately adjacent panels qualify.
    if master_divider_panels:
        for heading_position in tuple(headings):
            if not heading_position:
                continue
            key = section_by_pos.get(heading_position)
            if not key or key == 'cover':
                continue
            position = heading_position - 1
            while position > 0 and original[position - 1] in master_divider_panels:
                headings.add(position)
                section_by_pos[position] = key
                position -= 1
    # Content the user explicitly mapped from an unrecognized source heading
    # ("Where should this content appear?") belongs to its chosen section.
    # When that section has no recognized span of its own, adopt the
    # unrecognized span its blocks reference, so the section renders where
    # the source put the content instead of failing for a missing layout.
    adopted_headings = {}
    present_sections = set(section_by_pos.values())
    block_sections = {b.key: s.key for s in draft.sections for b in s.blocks}
    included_keys = {s.key for s in draft.sections if s.included} - set(draft.omitted_sections)
    position_by_ref = {source_ref(item): item.position for item in inspection.items
                       if item.part == "word/document.xml"}
    referenced_sections = {}
    for block in draft.blocks:
        target_section = block_sections.get(block.key)
        if block.source == "Omit" or target_section not in included_keys:
            continue
        for reference in (*block.references, *(t.reference for t in block.extra_tables)):
            position = position_by_ref.get(reference)
            if position is not None:
                referenced_sections.setdefault(position, set()).add(target_section)
    unmatched_run = []
    for position in range(1, len(original) + 2):
        if position <= len(original) and section_by_pos.get(position) == "unmatched":
            unmatched_run.append(position)
            continue
        if unmatched_run:
            candidates = set().union(
                *(referenced_sections.get(p, set()) for p in unmatched_run))
            if len(candidates) == 1:
                target_section = next(iter(candidates))
                if target_section not in present_sections:
                    for p in unmatched_run:
                        section_by_pos[p] = target_section
                    present_sections.add(target_section)
                    adopted_headings.update(
                        {p: target_section for p in unmatched_run if p in headings})
            unmatched_run = []
    divider_word_sections = {item.word_section for position in headings for item in items[position]}
    if section_key and section_key not in set(section_by_pos.values()):
        raise NativeLayoutError(f"The source layout does not contain the {section_key} section.")
    from app.monthly_report_native_notes import note_proofs, plain_visible, without_trailing_note
    native_note_proofs = note_proofs(document, original, inspection, section_by_pos, _DEFAULT_TEXT)
    from app.monthly_report_native_table_context import supplied_table_context
    # Preserved placement also includes mixed picture tables edited in place.
    # Only exact current cell values may authorize retaining adjacent context;
    # leave the broader placement/redaction receipt unchanged.
    context_table_refs = set(preserved_table_refs)
    for block in draft.blocks:
        if block.source == "Omit":
            continue
        for table in block.extra_tables:
            if table.reference not in context_table_refs:
                continue
            expected, _ = table_without_prices(native_tables[table.reference])
            if expected is None or (table.columns, table.rows) != (expected.columns, expected.rows):
                context_table_refs.discard(table.reference)
    table_context = {} if master else supplied_table_context(
        draft, original, items, section_by_pos, native_tables, context_table_refs,
        styles=document.styles.element)
    from app.monthly_report_native_table_flow import supplied_native_table_flows, rewrite_flow_paragraph
    table_flows = {} if master else supplied_native_table_flows(
        draft, original, items, section_by_pos, native_tables, context_table_refs,
        styles=document.styles.element, supplied_notes=supplied_notes, source_ref=source_ref,
        source_document=document)
    flow_rewrites = {position: text for flow in table_flows.values() for position, text in flow.rewrites}
    table_context.update({key: (flow.items, flow.remaining_text) for key, flow in table_flows.items()})
    unchanged_items.update(item.id for context, _ in table_context.values() for item in context
                           if item.position not in flow_rewrites)
    context_anchors = {key: original[context[0].position - 1]
                       for key, (context, _) in table_context.items()}
    # A source paragraph or table stays only when everything in it does. Words
    # beside a picture that is replaced or left out are written again.
    def cleared(item):
        position = item.position
        return (item.part == "word/document.xml" and section_by_pos[position] != "cover" and position not in headings
                and position not in inplace_table_positions and position not in flow_rewrites
                and any(other.note.startswith("Unmapped native SmartArt")
                        or other.kind in ("text", "table", "image") and other.id not in unchanged_items
                        for other in items[position]))

    stays = set().union(*unchanged.values(), (item.id for context, _ in table_context.values() for item in context))
    while lost := [key for key, kept in preserved_text.items() if any(map(cleared, kept))]:
        for key in lost:
            unchanged_items.difference_update({item.id for item in preserved_text.pop(key)} - stays)
    from app.monthly_report_native_pages import NativePages
    unchanged_positions = {item.position for item in inspection.items
                           if item.part == "word/document.xml" and item.id in unchanged_items}
    page_plan = NativePages(body, original, section_by_pos, headings, unchanged_positions, fresh=master, source_header_scope=source_header_scope)
    from app.monthly_report_native_empty_activity import empty_activity_panels
    empty_panels = empty_activity_panels(draft, original, section_by_pos, unchanged_positions, headings)
    from app.monthly_report_native_interior_tail import interior_picture_tails
    interior_roster_tails = interior_picture_tails(Path(original_path), original, section_by_pos)
    cleared_roster_picture_tails = []
    from app.monthly_report_native_photo_tail import empty_photo_tails
    unused_photo_tail_plan = empty_photo_tails(
        Path(original_path), draft, original, section_by_pos, unchanged_positions)
    unused_priority_prototypes = []
    cleared_activity_paragraphs = set()
    from app.monthly_report_native_empty_pages import empty_scorecard_pages
    empty_scorecard_plan = empty_scorecard_pages(original, section_by_pos)
    cleared_scorecard_paragraphs = set()
    from app.monthly_report_native_rate_label import unused_rate_labels
    unused_rate_label_plan = unused_rate_labels(
        Path(original_path), draft, original, section_by_pos, unchanged_positions)
    work_order_labels = _work_order_table_labels(original, items, section_by_pos)
    from app.monthly_report_native_text import (narrative_prototype, write_narrative,
                                                 header_contains_label)
    narrative_styles = {style.style_id: style.element for style in document.styles}
    # Freeze role boundaries before source text is cleared. Typography borrowing
    # must never look across a native section or independently mapped block.
    narrative_scopes = {
        element: (section_by_pos[position], next((item.suggested_slot for item in items[position]
            if item.suggested_slot and not item.suggested_slot.startswith('divider_')),
            _DEFAULT_TEXT.get(section_by_pos[position])))
        for position, element in enumerate(original, 1)
    }
    from app.monthly_report_narrative_table_roles import table_body_roles
    narrative_exclusions, neutral_narrative_scopes = table_body_roles(
        original, narrative_styles, document.styles.element, narrative_scopes, static_labels=_STATIC)
    narrative_role_anchors = {}
    for element in original:
        if element in narrative_exclusions:
            narrative_role_anchors.setdefault(narrative_scopes[element], element)
    text_prototypes = defaultdict(list)
    image_prototypes = defaultdict(list)
    table_prototypes = defaultdict(list)
    table_by_reference = {}  # pinned physical source table, never an ordinal guess
    section_ends = {}
    section_text = defaultdict(list)
    section_images = defaultdict(list)
    all_tables = [deepcopy(e) for e in original if e.tag == qn("w:tbl")
                  and not any(True for _ in e.iter(qn("a:blip")))]
    global_images = [deepcopy(paragraph) for position, e in enumerate(original, 1)
                     if section_by_pos[position] != "cover" and position not in headings
                     for paragraph in e.iter(qn("w:p"))
                     if any(True for _ in paragraph.iter(qn("a:blip")))
                     and not any(ancestor.tag == qn("w:p") for ancestor in paragraph.iterancestors())]
    global_text = [prototype for position, e in enumerate(original, 1)
                   if section_by_pos[position] != "cover" and position not in headings
                   and e.tag == qn("w:p") and e not in narrative_exclusions
                   and (prototype := narrative_prototype(e, narrative_styles, _STATIC, scopes=narrative_scopes)) is not None]
    from app.monthly_report_native_capital_rollover import disposable_paragraph, omission_prefix
    capital_prefix = omission_prefix(source_digest, draft.period)
    capital_omissions = {ref[len(capital_prefix):] for block in draft.blocks
                         if block.key in {"capital_renewal", "end_of_life"} and block.source != "Omit"
                         for ref in block.references if ref.startswith(capital_prefix)} if not master else set()
    cleared_capital = set()
    from app.monthly_report_picture_titles import read_titles, title_pages
    from app.monthly_report_visual_preservation import organization_page_slot
    drawn_pages = read_titles(inspection.items).roles
    for position, element in enumerate(original, 1):
        sec = section_by_pos[position]
        if element.tag == qn('w:sectPr'):
            continue
        if page_plan.reaches(section_ends.get(sec), element):
            section_ends[sec] = element
        if section_key and (sec != section_key or (section_key == "cover" and position > preview_cover_end)):
            body.remove(element)
            continue
        group = items[position]
        ordinary_suppressed_capital = (capital_omissions and sec == "capital" and position not in headings
            and len(group) == 1 and group[0].kind == "text" and group[0].id not in unchanged_items
            and source_ref(group[0]).removeprefix(f"docx:{source_digest}:") in capital_omissions
            and disposable_paragraph(element, document))
        current_payload = [item for item in group if item.kind in ("text", "table", "image")]
        if not (current_payload and all(item.id in unchanged_items for item in current_payload)
                and not any(item.note.startswith("Unmapped native SmartArt") for item in group)):
            _clear_hyperlinks(element)
        if sec == "cover":
            # Cover/company marks have a separate asset binding. Unsupported
            # SmartArt there must not lend source client facts to a fresh report.
            _clear_diagrams(element)
            _clear_hyperlinks(element)
            from app.monthly_report_native_design import clear_native_design_placeholders
            clear_native_design_placeholders(element, cover=any(
                item.kind == "native_layout" and item.note == "Native cover title and artwork" for item in group))
            if position <= (first_word_end or len(original)):
                _cover(element, draft, preserve_issue_date=preserve_issue_date,
                       styles=document.styles.element,
                       theme_fonts=_theme_latin_fonts(document))
            cover_images(element, group)
            continue
        group = items[position]
        if position in headings:
            if _is_native_divider_background(element, _text(element)):
                from app.monthly_report_native_design import clear_native_design_placeholders
                clear_native_design_placeholders(element)
                # Older saved mappings may have mistaken the images in a
                # grouped divider for organization photos. Their proven native
                # frames are already present; do not append another full-page
                # canvas for each previously selected constituent image.
                for item in group:
                    if item.kind != "image" or item.note != "Native divider artwork":
                        continue
                    for block in draft.blocks:
                        if (block.source != "Omit" and source_ref(item) in block.references
                                and block.asset_hashes):
                            digest = image_digest(str(source_path), image_cache_identity, item,
                                                         block.key not in ("cover_photo", "improvements"))
                            if digest in block.asset_hashes:
                                retained_images[block.key].add(digest)
            diagrams = [item for item in group if item.note == "Validated native SmartArt text"]
            unproved_diagram = (any(True for _ in element.iter(
                "{http://schemas.openxmlformats.org/drawingml/2006/diagram}relIds"))
                and (not diagrams or any(item.id not in unchanged_items for item in diagrams)
                     or any(item.note.startswith("Unmapped native SmartArt") for item in group)))
            if (unproved_diagram or (any(item.kind == "image" for item in group)
                    and not _is_native_divider_background(element, _text(element)))):
                _clear_images(element)
            continue
        if position in flow_rewrites:
            rewrite_flow_paragraph(element, flow_rewrites[position])
            page_plan.emitted(element)
            continue
        substantive = [item for item in group if item.kind in ("text", "table", "image")]
        if (substantive and all(item.id in unchanged_items for item in substantive)
                and not any(item.note.startswith("Unmapped native SmartArt") for item in group)):
            for item in substantive:
                if item.id in image_proofs:
                    owner, digest = image_proofs[item.id]
                    retained_images[owner].add(digest)
            for row_index, row in enumerate(element.findall(qn("w:tr"))):
                before = row.find("./" + qn("w:trPr") + "/" + qn("w:gridBefore"))
                logical_column = int(before.get(qn("w:val"), "0")) if before is not None else 0
                excluded = set(redacted_table_columns.get(position, ()))
                for cell in row.findall(qn("w:tc")):
                    span = cell.find("./" + qn("w:tcPr") + "/" + qn("w:gridSpan"))
                    width = int(span.get(qn("w:val"), "1")) if span is not None else 1
                    if (excluded.intersection(range(logical_column, logical_column + width))
                            and (position, row_index, logical_column) not in retained_mixed_cells):
                        _set_text(cell, "")
                    if (position, row_index, logical_column) in mixed_price_headers:
                        for node in cell.iter(qn("w:t")):
                            if node.text:
                                node.text = re.sub(r"Cost", "", node.text, flags=re.IGNORECASE)
                    logical_column += width
            continue
        text = _text(element)
        slots = [i.suggested_slot for i in group if i.suggested_slot and not i.suggested_slot.startswith("divider_")]
        slot = slots[0] if slots else _DEFAULT_TEXT.get(sec)
        picture_table = element.tag == qn("w:tbl") and any(item.kind == "image" for item in group)
        if element.tag == qn("w:tbl") and not picture_table:
            table_slot = next((i.suggested_slot for i in group if i.kind == "table" and i.suggested_slot), slot)
            native_shape = master_by_position.get(position)
            prototype = deepcopy(element)
            table_prototypes[table_slot].append((element, prototype))
            if sec == "capital" and table_slot == "capital_renewal":
                if matches_priority_prototype(element, raw_priority_nodes.get(position)):
                    unused_priority_prototypes.append(element)
            if native_shape is not None and native_shape.slot == table_slot:
                table_by_reference[native_shape.reference] = (element, prototype, native_shape)

        if any(i.kind == "image" for i in group):
            image_slot = next((i.suggested_slot for i in group if i.kind == "image" and i.suggested_slot), slot)
            frames = [element] if element.tag == qn("w:p") else [
                paragraph for paragraph in element.iter(qn("w:p"))
                if any(True for _ in paragraph.iter(qn("a:blip")))
                and not any(ancestor.tag == qn("w:p") for ancestor in paragraph.iterancestors())]
            for frame in frames:
                image_prototypes[image_slot].append((frame, deepcopy(frame)))
                section_images[sec].append(deepcopy(frame))
        if position in inplace_table_positions:
            # The values were updated at this exact source reference. When the
            # neighboring images lack current proof, replace only those frames;
            # never erase/reappend the already current technical table itself.
            _clear_images(element)
            continue
        if element.tag == qn("w:p") and text and text.casefold().strip() not in _STATIC:
            if re.fullmatch(r"(?:Monthly Training Update [–—-] )?" + _MONTH.pattern + r"(?: Activity)?", text, re.IGNORECASE):
                _set_text(element, _MONTH.sub(draft.period.label, text))
                page_plan.support.add(element)
            else:
                label = re.fullmatch(r"(Client Utility Rate Analysis)(?:\s+Author:.*)?", text, re.IGNORECASE)
                prototype = None if label or element in narrative_exclusions else narrative_prototype(element, narrative_styles, _STATIC, scopes=narrative_scopes)
                if prototype is not None:
                    text_prototypes[slot].append((element, prototype))
                    section_text[sec].append(deepcopy(prototype))
                _set_text(element, "")
                if sec == "activity":
                    cleared_activity_paragraphs.add(element)
                elif sec == "scorecards":
                    cleared_scorecard_paragraphs.add(element)
                elif ordinary_suppressed_capital:
                    cleared_capital.add(element)
                if label:
                    region = page_plan.owner.get(element)
                    properties = page_plan.regions[region].properties if region is not None else document.sections[-1]._sectPr
                    if not header_contains_label(document, properties, label[1]):
                        _set_text(element, label[1])
                        page_plan.support.add(element)
                for paragraph in element.iter(qn("w:p")):
                    if not _text(paragraph):
                        properties = paragraph.find(qn("w:pPr"))
                        if properties is not None:
                            for numbering in list(properties.findall(qn("w:numPr"))):
                                properties.remove(numbering)
                            numbering = OxmlElement("w:numPr")
                            number = OxmlElement("w:numId"); number.set(qn("w:val"), "0")
                            numbering.append(number); properties.append(numbering)
        # Freeze exact old picture ownership before redaction, not from the
        # empty output's appearance. Only a terminal subcontractor page may
        # later lose its obsolete explicit break; physical sections stay put.
        if (sec == "subcontractors" and element.tag == qn("w:p")
                and any(item.kind == "image" for item in group)
                and element.find(".//" + qn("w:sectPr")) is None
                and element.find("./" + qn("w:pPr") + "/" + qn("w:pageBreakBefore")) is not None):
            cleared_roster_picture_tails.append(element)
        # Every non-heading body picture/table is old report content. So is a
        # drawing: without its words it would print as a page of empty boxes.
        drawing = next((item for item in group if item.kind == "unsupported"
                        and item.note.startswith("Native Word drawing")), None)
        if drawing is not None:
            _clear_drawings(element)
            page = drawn_pages.get(drawing.id) or organization_page_slot(drawing.text, require_evidence=True)
            if sec == "organization" and page and element.tag == qn("w:p"):
                image_prototypes[page].append((element, deepcopy(element)))  # Its current picture goes here.
        _clear_images(element, preserve_decoration=any(
            item.word_section in divider_word_sections for item in group))
        if element.tag == qn("w:tbl"):
            if picture_table:
                for cell in element.iter(qn("w:tc")):
                    _set_text(cell, "")
                continue
            shape = master_by_position.get(position)
            columns = shape.columns if shape and shape.slot == table_slot else current_columns.get(table_slot)
            # For a same-width custom report design, a neutralized unsafe
            # source header can use the already-selected *current* schema's
            # non-monetary label. Otherwise retain the neutral Detail label.
            selected = current_columns.get(table_slot, ())
            if shape and len(selected) == len(columns):
                from app.monthly_report_content_policy import price_column
                columns = tuple(selected[n] if value.startswith("Detail ")
                                and not price_column(selected[n]) else value
                                for n, value in enumerate(columns))
            if master and columns:
                _table(element, columns, (), physical_indices=shape.indices if shape else (),
                       continuation=bool(shape and shape.continuation))
                continue
            native_rows = element.findall(qn("w:tr"))
            header_rows = 1
            if len(native_rows) > 1 and len(native_rows[0].findall(qn("w:tc"))) < len(native_rows[1].findall(qn("w:tc"))):
                header_rows = 2
            for index, row in enumerate(native_rows):
                for cell in row.iter(qn("w:tc")):
                    if index < header_rows:
                        header_text = _text(cell)
                        safe = (len(header_text) < 85 and header_text.casefold().strip() not in source_titles and not re.search(
                            r"@|\b(?:director|manager|price|cost|amount|total recommendations|hospital|medical|regional)\b|\d{3}[ .()-]*\d{3}[ .-]*\d{4}",
                            header_text, re.IGNORECASE))
                        if safe:
                            for text_node in cell.iter(qn("w:t")):
                                text_node.text = _MONTH.sub(draft.period.label, text_node.text or "")
                        else:
                            _set_text(cell, "")
                    else:
                        _set_text(cell, "")

    # A carried reference photograph has no frame of its own in a different
    # installed master. Never silently omit it or invent geometry when that
    # master has no usable cover frame; section-only previews are independent.
    photo = blocks.get("cover_photo")
    if (master and source_view is None and (not section_key or section_key == "cover")
            and photo is not None and photo.source != "Omit" and photo.asset_hashes
            and any(ref.startswith("docx:") and not ref.startswith(f"docx:{source_digest}:")
                    for ref in photo.references)
            and photo.asset_hashes[0] not in emitted_cover_images):
        raise NativeLayoutError("The source has no native picture frame for cover_photo.")

    def append_native(sec, prototype, *, before):
        clone = deepcopy(prototype)
        # A copied payload must not introduce another Word section boundary.
        for properties in list(clone.iter(qn("w:sectPr"))):
            properties.getparent().remove(properties)
        _clear_images(clone)
        _set_text(clone, "")
        before.addprevious(clone)
        page_plan.assigned(clone, before)
        return clone

    def text_anchor(sec, *, before, role=None):
        choices = [] if (sec, role) in neutral_narrative_scopes else (section_text.get(sec) or global_text)
        if choices:
            prototype = choices[0]
        else:
            prototype = OxmlElement("w:p")
        return append_native(sec, prototype, before=before), prototype

    from app.monthly_report_native_narrative_visibility import narrative_visibility_writer
    visible_narrative = narrative_visibility_writer(document)
    specs = {b.key: (s.key, b) for s in draft.sections for b in s.blocks}
    water_update_anchor = None
    water_order = next(([b.key for b in s.blocks] for s in draft.sections if s.key == "water"), [])
    water_update = blocks.get("water_monthly_update")
    if (water_update is not None and water_update.source != "Omit" and water_update.text
            and water_update.key not in unchanged and (not section_key or section_key == "water")
            and "water_monthly_update" in water_order and "water_reports" in water_order
            and water_order.index("water_monthly_update") < water_order.index("water_reports")):
        reports = blocks.get("water_reports")
        report_refs = (set(reports.references) | {t.reference for t in reports.extra_tables}
                       if reports is not None else set())
        vendor_anchor = next((element for position, element in enumerate(original, 1)
                              if section_by_pos.get(position) == "water" and position not in headings
                              and element.getparent() is body and any(
                                  item.kind in ("text", "table", "image") and
                                  (item.suggested_slot == "water_reports" or source_ref(item) in report_refs)
                                  for item in items[position])), None)
        old_anchors = text_prototypes.get("water_monthly_update", ())
        if vendor_anchor is not None and (not old_anchors or
                original.index(vendor_anchor) < original.index(old_anchors[0][0])):
            # Reserve the summary's position before vendor frames are replaced
            # or retained at their source anchors, even if draft blocks arrive
            # in a different order. Never move existing custom schema order.
            water_update_anchor = text_anchor("water", before=vendor_anchor, role="water_monthly_update")
    render_blocks = list(draft.blocks)
    from app.monthly_report_followups import report_text
    from app.monthly_report_model import ResolvedBlock
    for sec in ("issues", "proposals"):
        texts = [report_text(item) for item in draft.follow_ups
                 if item.included and not item.carryover_candidate
                 and ("issues" if item.category == "issue" else "proposals") == sec]
        if texts:
            key = "native_followups_" + sec
            specs[key] = (sec, type("TextSpec", (), {"type": "rich_text", "columns": ()})())
            render_blocks.append(ResolvedBlock(key, "This month", text="\n".join(texts)))
    proposal_section = next((section for section in draft.sections
                             if section.key == "proposals"), None)
    if (proposal_section is not None and "proposals" in included_keys
            and "proposals" in section_ends):
        from app.monthly_report_docx import _proposal_has_printable_content
        if not _proposal_has_printable_content(draft, proposal_section):
            # Included but empty Proposals prints "None"; the design's old
            # proposal payload is not current content and stays cleared.
            key = "native_proposals_none"
            specs[key] = ("proposals",
                          type("TextSpec", (), {"type": "rich_text", "columns": ()})())
            render_blocks.append(ResolvedBlock(key, "This month", text="None"))
    # Bound original chart occurrences are already proved against the exact
    # image bytes and source reference. Their body nodes may be retained rather
    # than emitted again; never infer chart ownership from visual appearance.
    organization_chart_roots = [
        original[item.position - 1] for item in inspection.items
        if item.part == "word/document.xml" and item.id in image_proofs
        and image_proofs[item.id][0] == "org_chart"
        and 0 < item.position <= len(original)
    ]
    organization_contact_diagram_roots = [
        original[item.position - 1] for item in inspection.items
        if item.part == "word/document.xml" and item.id in image_proofs
        and image_proofs[item.id][0] == "contact_matrix"
        and 0 < item.position <= len(original)
    ]
    # Approved workflow occurrences have the same exact-output ownership as
    # charts. Source-only diagrams can never acquire a current alt description.
    workflow_captions = {}
    uploaded_workflow_pages = set()
    organization_workflow_roots = [
        (original[item.position - 1], image_proofs[item.id][0])
        for item in inspection.items
        if item.part == "word/document.xml" and item.id in image_proofs
        and image_proofs[item.id][0] in ("business_hours_workflow", "after_hours_workflow")
        and 0 < item.position <= len(original)
    ]
    # Bind only exact, preserved current contact-table references. An unrelated
    # nearby source table cannot acquire a chart-page break.
    organization_contact_tables = [
        original[item.position - 1]
        for block in render_blocks if block.key == "contact_matrix" and block.source != "Omit"
        for table in block.extra_tables
        if table.reference in preserved_table_refs
        for item in [native_tables.get(table.reference)]
        if item is not None and item.section == "organization" and item.part == "word/document.xml"
        and 0 < item.position <= len(original) and original[item.position - 1].tag == qn("w:tbl")
    ]
    # Only explicitly supplied, source-proved roster nodes may receive the
    # contact-pair policy. Do not infer ownership from a nearby table's shape.
    roster_tables = [
        original[item.position - 1]
        for block in render_blocks if block.key == "subcontractor_matrix" and block.source != "Omit"
        for table in block.extra_tables if table.reference in preserved_table_refs
        for item in [native_tables.get(table.reference)]
        if item is not None and item.section == "subcontractors" and item.part == "word/document.xml"
        and 0 < item.position <= len(original) and original[item.position - 1].tag == qn("w:tbl")
    ]

    def new_text(block):
        """The words no kept source paragraph already prints."""
        if block.key in preserved_text:
            return ""
        return table_context[block.key][1] if block.text and block.key in table_context else block.text

    def new_tables(block):
        tables = []
        if block.rows:
            tables.append((tuple(c.title for c in specs[block.key][1].columns), block.rows, "", ()))
        tables.extend((t.columns, t.rows, t.reference, getattr(t, "bold_rows", ()))
                      for t in block.extra_tables
                      if t.reference not in preserved_table_refs and (t.rows or not master)
                      and not (block.key == "contact_matrix" and t.reference in suppressed_contact_refs))
        return tables

    def new_pictures(block):
        return [index for index, ref in enumerate(block.asset_hashes) if ref not in retained_images[block.key]]

    writing = []
    for block in render_blocks:
        if block.source == "Omit" or block.key not in specs or block.key in unchanged:
            continue
        sec = specs[block.key][0]
        if (section_key and sec != section_key) or sec in draft.omitted_sections:
            continue
        if not any((block.text, block.rows, block.extra_tables, block.asset_hashes, block.org_nodes)):
            continue
        if sec not in section_ends:
            raise NativeLayoutError(f"The source has no native layout for {sec}.")
        writing.append(block)
    from app.monthly_report_native_placement import PICTURE, TABLE, TEXT, PartPlaces
    places = PartPlaces(page_plan, section_ends, draft.sections)
    for block in writing:
        if block.key not in places.order:
            places.add_last(block.key, specs[block.key][0])
    cited = defaultdict(set)
    for block in draft.blocks:
        if block.source != "Omit":
            for reference in (*block.references, *(table.reference for table in block.extra_tables)):
                cited[reference].add(block.key)
    kinds = {"text": TEXT, "table": TABLE, "image": PICTURE}
    # An old frame which takes new content is the place of the part written
    # there, whatever it held in the earlier report.
    receives = {}
    for block in writing:
        for frames, kind, count in ((text_prototypes, TEXT, bool(new_text(block))),
                                    (table_prototypes, TABLE, len(new_tables(block))),
                                    (image_prototypes, PICTURE, len(new_pictures(block)) or bool(block.org_nodes))):
            for frame, _ in frames.get(block.key, ())[:count]:
                receives[page_plan._root(frame), kind] = block.key
    for position, element in enumerate(original, 1):
        sec = section_by_pos[position]
        if sec == "cover" or position in headings or element.tag == qn("w:sectPr") or element.getparent() is not body:
            continue
        places.holds_label(element, sec)
        for item in items[position]:
            if item.kind not in kinds:
                continue
            key = receives.get((element, kinds[item.kind]))
            if key is None:
                named = cited.get(source_ref(item), ())
                key = (image_proofs[item.id][0] if item.id in image_proofs else
                       next(iter(named)) if len(named) == 1 else item.suggested_slot or _DEFAULT_TEXT.get(sec))
                # A line of text near a picture, page or table part may be a
                # title for any of them. Only a written part's own words show
                # its place.
                if item.kind == "text" and (key not in specs or specs[key][1].type not in ("rich_text", "stock_text")):
                    continue
            places.holds(element, sec, key, kinds[item.kind])
    for block in sorted(writing, key=lambda block: places.order[block.key][1]):
        if (new_text(block) and not text_prototypes.get(block.key) and block.key not in context_anchors
                and (specs[block.key][0], block.key) not in narrative_role_anchors
                and not (block.key == "water_monthly_update" and water_update_anchor is not None)):
            places.reserve(block.key, TEXT)
        if new_tables(block) and not table_prototypes.get(block.key):
            places.reserve(block.key, TABLE)
        if (block.org_nodes or new_pictures(block)) and not image_prototypes.get(block.key):
            places.reserve(block.key, PICTURE)
    # Words typed beside a picture share its paragraph, which leaves the
    # document with the old picture. Give the new words a paragraph of their own.
    replaced_frames = {frame for block in writing if block.org_nodes or new_pictures(block)
                       for frame, _ in image_prototypes.get(block.key, ())}
    noted = {source_ref(item) for item in supplied_notes.values()}
    own_paragraphs = {
        block.key: append_native(specs[block.key][0], text_prototypes[block.key][0][1], before=text_prototypes[block.key][0][0])
        for block in writing if (new_text(block) or noted.intersection(block.references))
        and text_prototypes.get(block.key) and text_prototypes[block.key][0][0] in replaced_frames}

    def own_notes(block):
        """Take this part's kept notes, and the lines of its text that only repeat one."""
        relocated_notes, duplicate_note_lines = [], []
        for identity, item in supplied_notes.items():
            kind, note_id = identity.split(":", 1)
            if (source_ref(item) in block.references
                    and any(node.get(qn("w:id")) == note_id for node in body.iter(qn("w:" + kind + "Reference")))):
                # Current prose is not a bag of note substrings. Delete only
                # its exact trailing duplicate after proving the same native
                # occurrence survives in this block and remains visible.
                proof = native_note_proofs.get(identity)
                current_refs = [node for node in body.iter(qn("w:" + kind + "Reference"))
                                if node.get(qn("w:id")) == note_id]
                anchors = text_prototypes.get(block.key, ())
                owned_refs = [node for anchor, _ in anchors
                              for node in anchor.iter(qn("w:" + kind + "Reference"))
                              if node.get(qn("w:id")) == note_id]
                original_line = without_trailing_note(block.text, item.text.strip())
                residual = without_trailing_note(new_text(block), item.text.strip())
                if (proof is not None and proof[0] == block.key
                        and len(current_refs) == 1 and current_refs[0] is proof[1]
                        and len(owned_refs) == 1 and owned_refs[0] is proof[1]
                        and original_line is not None and residual is not None):
                    duplicate_note_lines.append(item.text.strip())
                if block.key not in preserved_text:
                    references = [node for anchor, _ in text_prototypes.get(block.key, ())
                                  for node in anchor.iter(qn("w:" + kind + "Reference"))
                                  if node.get(qn("w:id")) == note_id]
                    if references:
                        relocated_notes.append(deepcopy(references[0]))
                        for node in references:
                            node.getparent().remove(node)
        return relocated_notes, duplicate_note_lines

    # Before any part is written: replacing a picture takes its paragraph, and
    # the note marks still in it, out of the document.
    kept_notes = {block.key: own_notes(block) for block in writing}
    for block in writing:
        sec, spec = specs[block.key]
        text_value = new_text(block)
        relocated_notes, duplicate_note_lines = kept_notes[block.key]
        if text_value or relocated_notes:
            anchors = text_prototypes.get(block.key)
            context_anchor = context_anchors.get(block.key)
            role_anchor = narrative_role_anchors.get((sec, block.key))
            if block.key == "water_monthly_update" and water_update_anchor is not None:
                anchors = [water_update_anchor]
            elif context_anchor is not None and (not anchors or
                    original.index(context_anchor) < original.index(anchors[0][0])):
                # A newly added note still leads its section when the source's
                # only prior prose is now retained beside its exact table.
                anchors = [text_anchor(sec, before=context_anchor, role=block.key)]
            elif not anchors:
                anchors = [text_anchor(sec, before=role_anchor if role_anchor is not None else places.at(block.key, TEXT),
                                       role=block.key)]
            elif role_anchor is not None and original.index(role_anchor) < original.index(anchors[0][0]):
                # Borrow body typography without moving a leading note behind
                # the table that established this source caption's role.
                prototype = anchors[0][1]
                anchors = [(append_native(sec, prototype, before=role_anchor), prototype)]
            anchor, prototype = anchors[0]
            if anchor in replaced_frames:
                anchor = own_paragraphs[block.key]
            prototype = visible_narrative(prototype)
            # Context placement can select a different target than the old
            # owning paragraph. Prove the actual final narrative prototype,
            # after that selection, before removing any current note line.
            if plain_visible(prototype, document.styles.element):
                for note_line in duplicate_note_lines:
                    residual = without_trailing_note(text_value, note_line)
                    if residual is not None:
                        text_value = residual
            # Current prose is one flow, not one old canvas/page per new line.
            # Unchanged, source-proved text has already bypassed this writer.
            for index, value in enumerate(text_value.splitlines() or [""]):
                if index:
                    clone = deepcopy(prototype)
                    anchor.addnext(clone)
                    page_plan.assigned(clone, anchor)
                    anchor = clone
                write_narrative(anchor, prototype, value)
                if index == 0:
                    # Explicitly retained foot/endnotes move with rewritten
                    # prose; source-only references and reviewer history do not.
                    for note in relocated_notes:
                        run = OxmlElement("w:r")
                        properties = OxmlElement("w:rPr")
                        align = OxmlElement("w:vertAlign"); align.set(qn("w:val"), "superscript")
                        properties.append(align); run.append(properties); run.append(note)
                        anchor.append(run)
                page_plan.emitted(anchor)
        tables = new_tables(block)
        if tables:
            anchors = table_prototypes.get(block.key)
            if not anchors:
                weights = (tuple(_contact_column_weights(columns) for columns, *_ in tables)
                           if block.key == "contact_matrix" else ())
                from app.monthly_report_inspection_review import DESTINATIONS as INSPECTION_SECTIONS
                if block.key in INSPECTION_SECTIONS and not block.rows:
                    from app.monthly_report_inspection_review import COLUMNS as INSPECTION_COLUMNS, NAMED_COLUMNS
                    from app.monthly_report_source_scope import _current_inspection_table
                    if (len(tables) == len(block.extra_tables) and tables
                            and all(table.columns in (INSPECTION_COLUMNS, NAMED_COLUMNS) and
                                    _current_inspection_table(draft, block, table)
                                    for table in block.extra_tables)):
                        # The template need not have either inspection
                        # prototype. Only exact reviewed inspection tables get
                        # neutral, page-width geometry; unrelated tables keep
                        # their existing native-layout guard.
                        weights = tuple((145, 125, 105, 80, 75, 180)
                                        if table.columns == INSPECTION_COLUMNS else
                                        (120, 110, 90, 115, 70, 65, 140)
                                        for table in block.extra_tables)
                if weights and all(value is not None for value in weights):
                    # Use each recognized table's own literal schema, not an
                    # unrelated table or sibling column positions.
                    anchors = []
                    for value in weights:
                        anchor = append_native(sec, _standard_contact_table(9360, value), before=places.at(block.key, TABLE))
                        prototype = _standard_contact_table(_section_table_width(document, anchor), value)
                        for child in list(anchor):
                            anchor.remove(child)
                        for child in prototype:
                            anchor.append(deepcopy(child))
                        anchors.append((anchor, prototype))
                else:
                    width = len(tables[0][0])
                    prototype = next((table for table in all_tables
                                      if len(table.find(qn("w:tr")).findall(qn("w:tc"))) == width), None)
                    if prototype is None:
                        prototype = all_tables[0] if all_tables else None
                    if prototype is None:
                        raise NativeLayoutError(f"The source has no native table geometry for {block.key}.")
                    anchors = [(append_native(sec, prototype, before=places.at(block.key, TABLE)), prototype)]
            last = None
            emitted = set()
            # Column sets already emitted populated in this block: the repeat
            # proof for a header-only table. Computed up front so order in
            # `tables` does not decide whether a repeat is proved.
            populated_columns = {columns for columns, rows, *_ in tables if rows}
            for index, (columns, rows, table_reference, bold_rows) in enumerate(tables):
                shape = None
                if master and table_reference.startswith("master-table:"):
                    if table_reference not in table_by_reference:
                        raise NativeLayoutError("The pinned master table reference no longer identifies this source's native grid.")
                    anchor, prototype, shape = table_by_reference[table_reference]
                    if table_reference in emitted:
                        raise NativeLayoutError("The same native master table cannot receive two independent edits.")
                    emitted.add(table_reference)
                    if columns != shape.columns:
                        # A user may edit column labels, but not silently change
                        # a physical schema's width in a separate native frame.
                        if len(columns) != len(shape.columns):
                            raise NativeLayoutError("The edited master table has a different physical column count.")
                else:
                    anchor, prototype = anchors[min(index, len(anchors) - 1)]
                    from app.monthly_report_native_empty_headers import (
                        proved_plain_header, remove_terminal_page_break)
                    # #1171's proof system governs a contact block with
                    # populated current rows: it suppresses only the proved
                    # redundant source-empty headers and keeps the rest
                    # (manual, unproved, subclass or style-unproved tables).
                    # This gate only covers the shape #1171 never sees —
                    # populated contacts delivered as extra tables with no
                    # current rows on the block.
                    if (not master and not rows and columns in populated_columns
                            and not (block.key == "contact_matrix" and block.rows)
                            and proved_plain_header(
                                anchor if index < len(anchors) else prototype, columns)):
                        # A proved-empty repeat of a header already emitted
                        # populated in this block: drop it instead of writing
                        # another header-only table. A real source element is
                        # removed only when it is not live and carries no
                        # section boundary; a fresh clone is simply not added.
                        if index < len(anchors):
                            if (anchor.getparent() is not None and anchor not in page_plan.live
                                    and anchor not in page_plan.support and anchor not in page_plan.headings
                                    and anchor.find(".//" + qn("w:sectPr")) is None):
                                # The break that started this table's page
                                # goes with it when the page is terminal:
                                # a proved-empty page leaves no blank page.
                                remove_terminal_page_break(
                                    anchor, page_plan.live | page_plan.support
                                    | page_plan.headings)
                                anchor.getparent().remove(anchor)
                        continue
                    if index >= len(anchors):
                        anchor = deepcopy(prototype)
                        last.addnext(anchor)
                        page_plan.assigned(anchor, last)
                banded = bool(master and shape and shape.band_category and len(columns) == 7)
                _table(anchor, columns, rows, physical_indices=shape.indices if shape else (),
                       continuation=bool(shape and shape.continuation),
                       keep_all_rows_intact=(block.key == "contact_matrix"), template=prototype,
                       preserve_band_geometry=banded, bold_rows=bold_rows)
                if banded:
                    if shape.band_site_index >= len(draft.profile.facilities):
                        raise NativeLayoutError("The native work-order location is no longer selected.")
                    site = draft.profile.facilities[shape.band_site_index]
                    from app.monthly_report_model import BandedWorkOrderTable
                    current_band = next((t for t in block.extra_tables if t.reference == table_reference), None)
                    if isinstance(current_band, BandedWorkOrderTable):
                        # Reviewed-source bands must retain their explicit saved identity.
                        valid_identity = (current_band.band_site_key == site.key
                                          and current_band.band_category == shape.band_category)
                    else:
                        # The manual row editor preserves ReportTable. Its identity
                        # comes from this verified physical master region, not from
                        # an invented site label or from a reviewed-source receipt.
                        from app.monthly_report_model import ReportTable
                        valid_identity = (type(current_band) is ReportTable
                                          and len(current_band.rows) == 7
                                          and all(len(row) == 7 for row in current_band.rows))
                    if not valid_identity:
                        raise NativeLayoutError("The work-order grid site or category changed; review it before export.")
                    caption = OxmlElement("w:p")
                    properties = OxmlElement("w:pPr")
                    properties.append(OxmlElement("w:keepNext"))
                    caption.append(properties)
                    run = OxmlElement("w:r"); text = OxmlElement("w:t")
                    text.text = f"{site.title} — {'Non-PM' if shape.band_category == 'non_pm' else 'PM'} Work Orders"
                    run.append(text); caption.append(run)
                    anchor.addprevious(caption)
                    page_plan.assigned(caption, anchor)
                    page_plan.emitted(caption, kind="table-title")
                if master and shape and block.key == "work_orders" and rows:
                    from app.monthly_report_rolling_grid_style import fit_narrow_rolling_grid
                    fit_narrow_rolling_grid(anchor, columns)
                page_plan.emitted(anchor, kind="table")
                if block.key == "contact_matrix":
                    organization_contact_tables.append(anchor)
                elif block.key == "subcontractor_matrix":
                    roster_tables.append(anchor)
                label = work_order_labels.get(anchor)
                if label is not None and table_reference == source_ref_by_id[label[1]]:
                    # Empty-row normalization can re-emit an otherwise unchanged
                    # imported grid. Its exact source label remains useful, but
                    # an omitted/relocated table must not leave that label behind.
                    page_plan.support.add(label[0])
                from app.monthly_report_training_style import style_training_table
                style_training_table(anchor, table_reference)
                from app.monthly_report_training import matrix_title
                title = matrix_title(table_reference)
                if title:
                    caption = OxmlElement("w:p")
                    properties = OxmlElement("w:pPr")
                    properties.append(OxmlElement("w:keepNext"))
                    caption.append(properties)
                    run = OxmlElement("w:r")
                    text = OxmlElement("w:t"); text.text = title
                    run.append(text); caption.append(run)
                    anchor.addprevious(caption)
                    page_plan.assigned(caption, anchor)
                    page_plan.emitted(caption, kind="table-title")
                last = anchor
        images = []
        image_indexes = []
        if block.org_nodes:
            from app.monthly_report_workflow_uploads import WORKFLOW_KEYS
            if block.key in WORKFLOW_KEYS:
                raise NativeLayoutError('Outage workflows must be uploaded screenshots or PDFs from the asset manager.')
            from app.monthly_report_visuals import org_groups, org_page
            images = [org_page(block.org_nodes, n) for n in range(len(org_groups(block.org_nodes)))]
        elif block.asset_hashes:
            if asset_loader is None:
                raise NativeLayoutError("Native images require the saved asset resolver.")
            image_indexes = new_pictures(block)
            images = [asset_loader(block.asset_hashes[index]) for index in image_indexes]
        if images:
            from app.monthly_report_asset_layout import document_page_indexes, document_caption_problems, style_document_caption
            if document_caption_problems(block, draft.sources):
                raise NativeLayoutError("Shorten the source-page caption to at most three lines before generating.")
            document_indexes = document_page_indexes(block, draft.sources)
            anchors = image_prototypes.get(block.key)
            if not anchors:
                choices = section_images.get(sec) or global_images
                if (not choices and block.key in ("improvements", "cover_photo", "brand_logo", "client_logo")
                        and not all(i in document_indexes for i in image_indexes)):
                    raise NativeLayoutError(f"The source has no native picture frame for {block.key}.")
                # Technical content needs the section's page geometry, not an
                # old photograph. Empty chart pages can accept a new inline frame.
                prototype = choices[0] if choices else OxmlElement("w:p")
                anchors = [(append_native(sec, prototype, before=places.at(block.key, PICTURE)), prototype)]
            last = None
            photo_index = 0
            previous_document = False
            emitted_photo_roots = set()
            has_ordinary_photos = any(i not in document_indexes for i in image_indexes)
            unused_document_anchors = set()
            for index, data in enumerate(images):
                asset_index = image_indexes[index] if image_indexes else index
                source_page = asset_index in document_indexes
                anchor_index = photo_index if document_indexes else index
                anchor, prototype = anchors[min(anchor_index, len(anchors) - 1)]
                origin = anchor if anchor_index < len(anchors) else last
                origin_root = page_plan._root(origin)
                nested_document = source_page and origin_root is not origin
                future_photos = any((image_indexes[n] if image_indexes else n) not in document_indexes
                                    for n in range(index + 1, len(images)))
                if nested_document and (future_photos or (has_ordinary_photos and origin_root not in emitted_photo_roots)):
                    raise NativeLayoutError('A source page cannot split this native photo grid safely. Move the source page after its photos, or use a separate report-page section.')
                document_origin = (last if source_page and previous_document and last is not None
                                   and page_plan._root(last) is last else origin_root if nested_document else origin)
                technical = source_page or block.key not in ("improvements", "cover_photo", "brand_logo", "client_logo")
                if technical:
                    tail_space = (page_plan.trailing_picture_space(document,
                                  document_origin)
                                  if (source_page or page_plan.protected(document_origin))
                                  and index == len(images) - 1 else 0)
                    has_caption = asset_index < len(block.asset_captions) and bool(block.asset_captions[asset_index].strip())
                    if source_page and has_caption:
                        tail_space += 800  # Three controlled 10pt lines plus paragraph spacing.
                    clone = page_plan.technical_picture(document, document_origin, data,
                                                        new_page=index > 0 or (source_page and bool(retained_images[block.key])),
                                                        caption=bool(block.asset_captions) and not source_page, tail_space=tail_space,
                                                        minimum_width=7200 if source_page and has_caption else 0)
                else:
                    clone = deepcopy(prototype)
                    # A footnote mark belongs to the words, not to the new picture.
                    for node in list(clone.iter(qn("w:sectPr"), qn("w:footnoteReference"), qn("w:endnoteReference"))):
                        node.getparent().remove(node)
                    _set_text(clone, "")
                    _replace_image(document, clone, data, contain=block.key == "improvements")
                    if previous_document:
                        from docx.text.paragraph import Paragraph
                        first_paragraph = clone if clone.tag == qn("w:p") else next(clone.iter(qn("w:p")), None)
                        if first_paragraph is not None:
                            Paragraph(first_paragraph, document._body).paragraph_format.page_break_before = True
                if nested_document:
                    if previous_document and document_origin is last:
                        last.addnext(clone)
                    elif origin_root in emitted_photo_roots or anchor_index >= len(anchors):
                        origin_root.addnext(clone)
                    else:
                        origin_root.addprevious(clone)
                    page_plan.emitted(clone, origin_root, kind="picture")
                    if anchor_index < len(anchors):
                        unused_document_anchors.add(anchor)
                elif anchor_index < len(anchors):
                    anchor.addprevious(clone)
                    page_plan.emitted(clone, anchor, kind="picture")
                    # The old frame may own the section boundary. Keep that
                    # boundary until page accounting has finished its reflow.
                    if source_page:
                        unused_document_anchors.add(anchor)
                    elif anchor.find(".//" + qn("w:sectPr")) is None:
                        unused_document_anchors.discard(anchor)
                        anchor.getparent().remove(anchor)
                else:
                    last.addnext(clone)
                    page_plan.emitted(clone, last, kind="picture")
                last = clone
                if block.key == "org_chart":
                    organization_chart_roots.append(clone)
                elif block.key == "contact_matrix":
                    organization_contact_diagram_roots.append(clone)
                elif block.key in ("business_hours_workflow", "after_hours_workflow"):
                    organization_workflow_roots.append((clone, block.key))
                    uploaded_workflow_pages.add(clone)
                if not source_page:
                    emitted_photo_roots.add(page_plan._root(clone))
                    unused_document_anchors.discard(anchor)
                    photo_index += 1
                previous_document = source_page
                caption_index = image_indexes[index] if image_indexes else index
                if caption_index < len(block.asset_captions) and block.asset_captions[caption_index].strip():
                    choices = section_text.get(sec) or global_text
                    caption = deepcopy(choices[0]) if choices and not source_page else OxmlElement("w:p")
                    for properties in list(caption.iter(qn("w:sectPr"))):
                        properties.getparent().remove(properties)
                    _clear_images(caption)
                    _set_text(caption, block.asset_captions[caption_index])
                    if source_page:
                        from docx.text.paragraph import Paragraph
                        style_document_caption(Paragraph(caption, document._body))
                    clone.addnext(caption)
                    page_plan.emitted(caption, clone, kind="caption")
                    if block.key in ("business_hours_workflow", "after_hours_workflow"):
                        workflow_captions[clone] = caption
                    last = caption
            # A document page did not consume a photo frame. Remove only its
            # now-unused, boundary-free cleared anchor after all photos had a
            # chance to reuse it, including in protected source regions.
            for old_anchor in unused_document_anchors:
                parent = old_anchor.getparent()
                if parent is not None and _discardable_picture_anchor(old_anchor):
                    parent.remove(old_anchor)
                    if parent.tag == qn("w:tc") and not parent.findall(qn("w:p")):
                        parent.append(OxmlElement("w:p"))
        # Never deliver a file that is quietly missing reviewed content.
        if page_plan.unplaced or any(node.getparent() is not body for node in page_plan.live):
            title = next((section.title for section in draft.sections if section.key == sec), sec)
            raise NativeLayoutError(f"Some reviewed content for {title} has no safe place in this saved design. "
                                    "Choose another report design, then create the files again.")
    places.release()
    if section_key:
        selected_positions = [position for position, sec in section_by_pos.items()
                              if sec == section_key and original[position - 1].tag != qn("w:sectPr")
                              and (section_key != "cover" or position <= preview_cover_end)]
        closing = None
        if selected_positions:
            for element in original[max(selected_positions) - 1:]:
                properties = element if element.tag == qn("w:sectPr") else element.find(".//" + qn("w:sectPr"))
                if properties is not None:
                    closing = deepcopy(properties)
                    break
        if closing is not None:
            # The selected range's final paragraph break becomes the document's
            # terminal section properties. Keeping both opens an empty next page.
            last_selected = original[max(selected_positions) - 1]
            last_boundary = last_selected.find(".//" + qn("w:sectPr"))
            if last_boundary is not None:
                last_boundary.getparent().remove(last_boundary)
            for existing in list(body.findall(qn("w:sectPr"))):
                body.remove(existing)
            body.append(closing)
            page_plan.owner[closing] = page_plan.owner[last_selected]

    from app.monthly_report_native_empty_capital import remove_unused_priority_prototypes
    remove_unused_priority_prototypes(draft, unused_priority_prototypes, body, page_plan, original, native_tables, context_table_refs)

    from app.monthly_report_native_empty_contacts import remove_unused_contact_headers
    remove_unused_contact_headers(unused_contact_roots, body, page_plan)

    contact = next((block for block in draft.blocks if block.key == "contact_matrix"), None)
    if contact is not None and not contact.rows and not any(table.rows for table in contact.extra_tables):
        # An explicitly empty current contact table must not leave an orphan
        # heading below an independently retained chart. Other source tables and
        # any boundary-bearing or emitted table keep their existing page proof.
        for anchor, _ in table_prototypes.get("contact_matrix", ()):
            if (anchor.getparent() is not None and anchor not in page_plan.live
                    and anchor.find(".//" + qn("w:sectPr")) is None):
                anchor.getparent().remove(anchor)

    # Source notes and comments are source facts, not current report content.
    explicit_notes = set(supplied_notes)
    for node in list(body.iter()):
        if node.tag in (qn("w:footnoteReference"), qn("w:endnoteReference")):
            kind = "footnote" if node.tag == qn("w:footnoteReference") else "endnote"
            if kind + ":" + node.get(qn("w:id"), "") not in explicit_notes:
                node.getparent().remove(node)
    footer = blocks.get('footer_text')
    reviewed_footers = defaultdict(set)
    if footer is not None and footer.source != 'Omit' and draft.address_line.strip():
        for item in inspection.items:
            if (item.kind == 'text' and item.part.startswith('word/footer')
                    and source_ref(item) in footer.references):
                reviewed_footers['/' + item.part].add(item.position)
    for part in list(document.part.package.parts):
        name = str(part.partname)
        if not name.startswith(("/word/header", "/word/footer")) or not hasattr(part, "element"):
            continue
        header_occurrences = _header_image_occurrences(part, inspection)
        approved_header_nodes = set()
        header_logo_replacements = []
        _clear_diagrams(part.element)
        _clear_hyperlinks(part.element)
        for paragraph in part.element.iter(qn("w:p")):
            selected = reviewed_footers.get(name, ())
            position = part.element.index(paragraph) + 1 if paragraph.getparent() is part.element else None
            if position in selected:
                # Starting Report combines selected footer paragraphs into one
                # current value. Emit it once per physical part, at that part's
                # first selected paragraph; shared section routes reuse the part.
                value = draft.address_line.strip() if position == min(selected) else ''
                if _set_reviewed_footer_text(paragraph, value):
                    continue
            visible = deepcopy(paragraph)
            for fallback in list(visible.iter("{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback")):
                fallback.getparent().remove(fallback)
            from app.monthly_report_import import _remove_page_field_results
            _remove_page_field_results(visible, [])
            text = _text(visible)
            if "enfrasolutions.com" in text.casefold():
                # The presence of ENFRA's domain does not prove the rest of
                # an old header/footer belongs to the current client. A fresh
                # report without a reviewed corporate footer must not retain
                # a prior client's appended name/address in that same run.
                # Prefer the current report's explicit address; otherwise
                # retain only positively identified company/domain wording.
                safe_footer = draft.address_line.strip() or "ENFRA | enfrasolutions.com"
                if text != safe_footer:
                    _set_text(paragraph, safe_footer)
                continue
            if (text and "enfrasolutions.com" not in text.casefold()
                    and not re.fullmatch(r"(?:enfra|author:|client utility rate analysis)(?:\s+(?:author:|client utility rate analysis))*", text.strip(), re.IGNORECASE)
                    and not text.strip().isdigit()):
                _set_text(paragraph, "")
        header_logos = {key: blocks[key] for key in ("brand_logo", "client_logo")
                        if key in blocks and blocks[key].source != "Omit" and blocks[key].asset_hashes}
        if header_logos:
            if asset_loader is None:
                raise NativeLayoutError("Report branding requires the saved asset resolver.")
            header_bindings = defaultdict(list)
            for node, attr, item in header_occurrences:
                header_bindings[item.id].append((node, attr))
            for source_item in inspection.items:
                if source_item.kind != "image" or source_item.part != name.lstrip("/"):
                    continue
                reference = source_ref(source_item)
                explicit_roles = {block.key for block in draft.blocks
                                  if reference in block.references}
                role = (next(iter(explicit_roles)) if len(explicit_roles) == 1 else
                        "" if explicit_roles else source_item.image_role)
                logo = header_logos.get(role)
                if logo is None:
                    continue
                if source_item.id not in header_bindings:
                    raise NativeLayoutError(
                        "The selected header logo occurrence could not be matched safely. "
                        "Review its source artwork before generating this report.")
                if role == "brand_logo" and unchanged_master_brand and not explicit_roles:
                    # An unchanged, verified cover brand may have a distinct
                    # native header variant. Preserve that variant unless this
                    # exact header occurrence was deliberately mapped. Approval
                    # belongs to these nodes, not independent uses of equal bytes.
                    approved_header_nodes.update(node for node, _ in header_bindings[source_item.id])
                    continue
                if image_matches(source_item, role, logo.asset_hashes):
                    if explicit_roles == {role}:
                        for node, _ in header_bindings[source_item.id]:
                            header_logo_replacements.append(_contain_unchanged_cover_logo(node, source_path, source_item, part, defer=True))
                    approved_header_nodes.update(node for node, _ in header_bindings[source_item.id])
                    continue
                rid, image = part.get_or_add_image(BytesIO(asset_loader(logo.asset_hashes[0])))
                for node, attr in header_bindings[source_item.id]:
                    original_bytes = part.related_parts[node.get(attr)].blob
                    node.set(attr, rid)
                    # Replacement authority is already established here. Fit
                    # changed catalog bytes too, but retain an unmapped native
                    # crop when raw PNG bytes already match the chosen asset.
                    if explicit_roles == {role} or original_bytes != image.blob:
                        header_logo_replacements.append((node, image.px_width, image.px_height))
                    # Current client artwork is authorized at this occurrence,
                    # not at every source location containing equal bytes.
                    approved_header_nodes.add(node)
        plans = [(_contain_cover_logo(*entry, part, defer=True) if isinstance(entry, tuple) else entry)
                 for entry in header_logo_replacements]
        for plan in plans:
            if plan is not None:
                plan()
        if master:
            approved = set()
            if brand and brand.source != "Omit" and brand.asset_hashes and asset_loader:
                approved.add(hashlib.sha256(asset_loader(brand.asset_hashes[0])).hexdigest())
            _remove_unapproved_header_images(part, approved, approved_header_nodes)
    for panel in empty_panels:
        panel.remove_if_empty(body, page_plan, cleared_activity_paragraphs)
    for plan in unused_rate_label_plan:
        plan.apply(body, page_plan)
    empty_scorecard_plan.apply(body, page_plan, cleared_scorecard_paragraphs)
    for node in cleared_capital - page_plan.live - page_plan.support - page_plan.headings:
        if node.getparent() is body and not _text(node):
            body.remove(node)
    page_plan.finish(document=document)
    for plan in unused_photo_tail_plan:
        plan.apply(body, page_plan, cleared_activity_paragraphs)
    for plan in interior_roster_tails:
        plan.apply(body, page_plan)
    for node in cleared_roster_picture_tails:
        if (node.getparent() is not body or not _discardable_picture_anchor(node)
                or node in page_plan.live or node in page_plan.support or node in page_plan.headings):
            continue
        tail = list(node.itersiblings())
        if (not tail or tail[-1].tag != qn("w:sectPr")
                or any(not _discardable_picture_anchor(part) or part in page_plan.live
                       or part in page_plan.support or part in page_plan.headings for part in tail[:-1])):
            continue
        properties = node.find(qn("w:pPr"))
        for obsolete in list(properties.findall(qn("w:pageBreakBefore"))):
            # False can suppress an inherited style break; retain that override.
            if obsolete.get(qn("w:val"), "true").lower() not in {"0", "false", "off"}:
                properties.remove(obsolete)
    from app.monthly_report_roster_pagination import keep_contact_groups
    from docx.table import Table
    for node in dict.fromkeys(roster_tables):
        if node.getparent() is body:
            table = Table(node, document._body)
            if table.rows:
                keep_contact_groups(table, tuple(cell.text for cell in table.rows[0].cells))
    from app.monthly_report_scorecard_seam import fill_scorecard_seam
    for divider in dict.fromkeys(scorecard_dividers):
        fill_scorecard_seam(document, divider)
    # Newly rendered chart pages and contact tables are separate content.
    # Only act on exact output nodes from these two blocks, after page-plan
    # cleanup, so no source page, omitted chart or unrelated table is moved.
    chart_nodes = [node for node in organization_chart_roots if node.getparent() is body]
    contact_nodes = [node for node in organization_contact_tables if node.getparent() is body]
    from app.monthly_report_organization_page_policy import (
        label_current_diagram, repeat_current_contact_headers, separate_current_diagrams,
    )
    workflow_nodes = [(node, key) for node, key in organization_workflow_roots
                      if node.getparent() is body]
    for node in chart_nodes:
        label_current_diagram(node, "org_chart")
    for node, key in workflow_nodes:
        label_current_diagram(node, key)
    for table in contact_nodes:
        repeat_current_contact_headers(table)
    separate_current_diagrams(body, chart_nodes, [node for node, _ in workflow_nodes])
    if (chart_nodes or workflow_nodes) and contact_nodes:
        # Move only an exact adjacent current contact table and chart, never
        # crossing unrelated material or an explicit section boundary.
        if chart_nodes and len(chart_nodes) == len(contact_nodes) == 1:
            chart, table = chart_nodes[0], contact_nodes[0]
            if (table.getnext() is chart and
                    not any(node.find(".//" + qn("w:sectPr")) is not None for node in (chart, table))):
                chart.addnext(table)
        for chart in chart_nodes:
            _remove_duplicate_divider_chart_break(chart, body)
        nodes = list(body)
        first_table = min(contact_nodes, key=nodes.index)
        earlier_diagrams = [
            node for node in (*chart_nodes, *(node for node, _ in workflow_nodes))
            if nodes.index(node) < nodes.index(first_table)
        ]
        if earlier_diagrams:
            # A workflow page break after the chart is NOT proof that contacts
            # start after the workflow. Anchor to the last approved diagram.
            chart_index = max(nodes.index(node) for node in earlier_diagrams)
            # Keep an immediately preceding, unambiguous contacts heading on
            # the same page as the table. Do not move unrelated text.
            target = first_table
            previous = first_table.getprevious()
            if (previous is not None and previous.tag == qn("w:p")
                    and nodes.index(previous) > chart_index
                    and title_pages(_text(previous)) == ("contact_matrix",)):
                target = previous
            table_index = nodes.index(target)
            intervening = nodes[chart_index + 1:table_index]
            def active_page_break(node):
                return any(item.get(qn("w:val"), "1").lower() not in {"0", "false", "off"}
                           for item in node.iter(qn("w:pageBreakBefore")))
            def page_section_break(node):
                for section in node.iter(qn("w:sectPr")):
                    kind = section.find(qn("w:type"))
                    if kind is None or kind.get(qn("w:val"), "nextPage") in {"nextPage", "oddPage", "evenPage"}:
                        return True
                return False
            target_break = target.tag == qn("w:p") and active_page_break(target)
            existing_break = target_break or any(
                any(br.get(qn("w:type")) == "page" for br in node.iter(qn("w:br")))
                or active_page_break(node) or page_section_break(node)
                for node in intervening)
            if not existing_break:
                paragraph = OxmlElement("w:p")
                properties = OxmlElement("w:pPr")
                properties.append(OxmlElement("w:pageBreakBefore"))
                paragraph.append(properties)
                target.addprevious(paragraph)
    page_plan.drop_emptied_lines()
    # Occurrence-local transformation after #754-era native output assembly
    # and scorecard seam processing. Preserve original shared image parts.
    from app.monthly_report_native_section_inclusion import apply_native_section_choices
    apply_native_section_choices(document, draft, original, headings, section_by_pos, page_plan)
    from app.monthly_report_divider_monochrome import monochrome_divider_photos
    monochrome_divider_photos(document, divider_photo_roots)
    from app.monthly_report_divider_numerals import fit_proposals_numeral
    fit_proposals_numeral(document, section_key=section_key)
    from app.monthly_report_native_design import name_report_in_contents_notice
    name_report_in_contents_notice(body)
    from app.monthly_report_native_section_inclusion import retitle_adopted_native_headings
    retitle_adopted_native_headings(document, draft, original, adopted_headings)
    from app.monthly_report_semantic_headings import mark_native_section_headings
    # Navigation metadata belongs to the derivative only; source geometry,
    # visible style, header/artwork and report contents remain unchanged.
    navigable = {section.key for section in draft.sections if section.included}
    if section_key is not None:
        navigable.intersection_update((section_key,))
    mark_native_section_headings(document, original, headings, section_by_pos, navigable)
    from app.monthly_report_organization_titles import retitle_native_organization
    retitle_native_organization(document, draft, original, headings, section_by_pos, navigable)
    from app.monthly_report_organization_titles import (
        remove_excluded_organization_heading, remove_orphaned_leading_separator,
    )
    removed_org_headings = remove_excluded_organization_heading(
        document, draft, original, headings, section_by_pos)
    remove_orphaned_leading_separator(document, page_plan, original, removed_org_headings)
    from app.monthly_report_native_organization_balance import balance_organization
    from app.monthly_report_native_workflow_pages import set_uploaded_workflow_pages
    handled_workflows = set_uploaded_workflow_pages(document, (node for node, _ in workflow_nodes),
                                                    workflow_captions)
    if uploaded_workflow_pages - handled_workflows:
        raise NativeLayoutError("A reviewed outage workflow page could not be isolated safely. Review this report's workflow upload before generating.")
    current_workflows = tuple(node for node, _ in workflow_nodes if node not in handled_workflows)
    current_matrices = tuple(node for node in organization_contact_diagram_roots
                             if node.getparent() is body)
    balance_organization(document, page_plan,
                         (*chart_nodes, *current_matrices, *current_workflows), contact_nodes,
                         fit=(*current_matrices, *current_workflows), landscape_charts=chart_nodes)
    if source_region_observer is not None:
        source_region_observer(body, page_plan)
    # Issue page links belong to the issue, not the independent Report pages
    # pipeline. Emit them inside the native Issues section only, after all
    # template/section transformations have settled. No source is approved here.
    if (section_key in (None, "issues")
            and any(section.key == "issues" and section.included for section in draft.sections)):
        from app.monthly_report_issue_evidence_render import selected_issue_pages, append_issue_evidence
        if selected_issue_pages(draft):
            anchor = section_ends.get("issues")
            written = [node for node in body if node in page_plan.live and page_plan.logical_owner.get(node) == "issues"]
            if written and (anchor is None or anchor.getparent() is not body or body.index(anchor) <= body.index(written[-1])):
                # The section's old last line was replaced or is itself new:
                # these pages follow the last words or picture written here.
                last = written[-1]
                closes = last.find(".//" + qn("w:sectPr")) is not None
                anchor = page_plan.close_after(last) if closes else last.getnext()
            if anchor is None or anchor.getparent() is not body:
                # Reflow can discard the original final Issues paragraph. Use
                # the source-owned physical region map after cleanup; never
                # append issue evidence after a different logical section.
                positions = [p for p, sec in section_by_pos.items()
                             if sec == "issues" and original[p - 1].tag != qn("w:sectPr")]
                regions = {page_plan.owner.get(original[p - 1]) for p in positions}
                regions.discard(None)
                anchor = None
                if regions:
                    last_region = max(regions)
                    anchor = next((node for node in body
                                   if (region := page_plan.owner.get(node)) is not None
                                   and region > last_region), None)
                    # Only an Issues section that was last in the source may
                    # append before the document's terminal section property.
                    if anchor is None and not any(
                            section_by_pos.get(p) != "issues"
                            for p in range(max(positions) + 1, len(original) + 1)
                            if original[p - 1].tag != qn("w:sectPr")):
                        anchor = body.find(qn("w:sectPr"))
            if anchor is None or anchor.getparent() is not body:
                raise NativeLayoutError("The native Issues section has no safe evidence anchor. Review the selected design.")
            append_issue_evidence(document, draft, before=anchor)
    # Exact current client-logo occurrences and a uniquely identified title
    # are the only cover shapes eligible for collision correction.
    from app.monthly_report_cover_collision import avoid_cover_logo_collision
    cover_roots = tuple(original[position - 1] for position, section in section_by_pos.items()
                        if section == "cover" and position <= (first_word_end or len(original))
                        and original[position - 1].getparent() is body)
    avoid_cover_logo_collision(cover_roots, current_client_logo_nodes, draft.profile.title)
    from app.monthly_report_cover_title_logo import reserve_title_for_client_logo
    from app.monthly_report_text_measure import wrapped_line_count
    styles, theme_fonts = document.styles.element, _theme_latin_fonts(document)

    def title_fits(paragraph, title, available):
        groups = _branch_groups(paragraph)
        if len(groups) != 1 or '\n' in title or '\t' in title:
            return False
        nodes = next(iter(groups.values()))
        runs = {next((a for a in node.iterancestors() if a.tag == qn('w:r')), None)
                for node in nodes}
        if len(runs) != 1 or None in runs:
            return False
        metrics = _run_metrics(paragraph, next(iter(runs)), styles, theme_fonts)
        measured = _char_widths(title, metrics, 11) if metrics else None
        margin = max(.5, available * .01)
        return (measured is not None and available > margin
                and wrapped_line_count(title, measured, available - margin, available - margin) == 1)

    reserve_title_for_client_logo(
        cover_roots, current_client_logo_nodes, draft.profile.title,
        widths=_available_widths, can_fit=title_fits,
        fit=lambda paragraph, title: _fit_cover_title(paragraph, 1, title, styles, theme_fonts))
    for table, expected_xml in capital_review_nodes:
        if table.getparent() is not body or table.xml != expected_xml:
            raise NativeLayoutError("The carried asset schedule changed during rendering. Review its layout before creating this report.")
    result = BytesIO()
    document.save(result)
    # Prune image relationships which became unused after old payload removal.
    with tempfile.TemporaryDirectory(prefix="native-report-") as folder:
        output = Path(folder) / "report.docx"
        output.write_bytes(result.getvalue())
        return passive_docx(output)
