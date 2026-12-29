"""Dedicated native pages for already-reviewed, uploaded workflow image parts."""
from copy import deepcopy
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, Twips
from docx.text.paragraph import Paragraph
from docx.enum.text import WD_ALIGN_PARAGRAPH
from app.monthly_report_native_organization_balance import _active_page_break, _emitted_section_properties, _empty_paragraph


def _closing(node):
    if node is None:
        return None
    if node.tag == qn('w:sectPr'):
        return node
    return node.find('./' + qn('w:pPr') + '/' + qn('w:sectPr'))


def _break(properties):
    tail = OxmlElement('w:p')
    ppr = tail.get_or_add_pPr()
    spacing = OxmlElement('w:spacing')
    for key, val in {'before': '0', 'after': '0', 'line': '20', 'lineRule': 'exact'}.items():
        spacing.set(qn('w:' + key), val)
    ppr.append(spacing)
    ppr.append(properties)
    return tail


def _next_page(properties):
    kind = properties.find(qn('w:type'))
    if kind is None:
        kind = OxmlElement('w:type')
        properties.insert_element_before(kind, 'w:pgSz', 'w:pgMar', 'w:pgNumType', 'w:cols')
    kind.set(qn('w:val'), 'nextPage')


def _picture_frame(node):
    frames = list(node.iter(qn('wp:inline')))
    if (node.tag != qn('w:p') or len(frames) != 1
            or len(list(node.iter(qn('a:blip')))) != 1
            or any(True for _ in node.iter(qn('wp:anchor')))
            or any((t.text or '').strip() for t in node.iter(qn('w:t')))):
        return None
    frame = frames[0]
    extent = frame.find(qn('wp:extent'))
    transform = frame.find('.//' + qn('pic:spPr') + '/' + qn('a:xfrm'))
    inner = transform.find(qn('a:ext')) if transform is not None else None
    if (extent is None or inner is None or any(transform.get(k) not in (None, '0', 'false')
            for k in ('rot', 'flipH', 'flipV')) or any(True for _ in frame.iter(qn('a:srcRect')))):
        return None
    try:
        width, height = (int(extent.get(k)) for k in ('cx', 'cy'))
    except (ValueError, TypeError):
        return None
    if min(width, height) <= 0 or any(extent.get(k) != inner.get(k) for k in ('cx', 'cy')):
        return None
    return frame, extent, inner, width, height


def _emptied_lines(node, forward):
    """The emptied source lines beside this picture's page, and what stands past them."""
    lines = []
    step = (lambda item: item.getnext()) if forward else (lambda item: item.getprevious())
    node = step(node)
    while (node is not None and _closing(node) is None and _empty_paragraph(node)
           and not (forward and _active_page_break(node))):
        lines.append(node)
        node = step(node)
    return lines, node


def _drop_lines(lines, picture):
    """Remove lines that would print as a blank page, keeping what links to them."""
    for line in lines:
        for mark in [*line.iter(qn('w:bookmarkStart')), *line.iter(qn('w:bookmarkEnd'))]:
            picture.append(mark)
        line.getparent().remove(line)


def set_uploaded_workflow_pages(document, workflows, captions):
    """Move no unrelated content, change no image bytes, and return handled roots.

    Only already emitted current-upload inline images qualify. An original
    anchored/multi-object group is deliberately never unwrapped or rewritten.
    Each qualifying image (including a selected PDF page image) owns a section.
    """
    body = document.element.body
    handled = set()
    for node in dict.fromkeys(workflows):
        if node.getparent() is not body or (frame := _picture_frame(node)) is None:
            continue
        original = _closing(node)
        caption = captions.get(node)
        if caption is not None and node.getnext() is not caption:
            continue
        tail = caption if caption is not None else node
        lines, following = _emptied_lines(tail, forward=True)
        if following is not None and _active_page_break(following):
            _drop_lines(lines, node)
        following = tail.getnext()
        settings = original if original is not None else _emitted_section_properties(tail)
        if settings is None:
            continue
        page = deepcopy(settings)
        size, margins = page.find(qn('w:pgSz')), page.find(qn('w:pgMar'))
        if size is None or margins is None:
            continue
        inline, extent, inner, img_w, img_h = frame
        try:
            axes = sorted((int(size.get(qn('w:w'))), int(size.get(qn('w:h')))))
        except (ValueError, TypeError):
            continue
        if min(axes) < 6000 or max(axes) > 24000:
            continue
        wide = img_w > img_h
        w, h = axes[::-1] if wide else axes
        for key, val in {'w': w, 'h': h, 'orient': 'landscape' if wide else 'portrait'}.items():
            size.set(qn('w:' + key), str(val))
        # Symmetric bounds center the image on the physical page. Reserve
        # room for a caption, the section-closing paragraph and chrome.
        try:
            edge = max(720, *(int(margins.get(qn('w:' + edge), '0')) + 240
                              for edge in ('header', 'footer')))
        except (ValueError, TypeError):
            continue
        if edge * 2 >= min(w, h) - 2400:
            continue
        for key in ('left', 'right', 'top', 'bottom'):
            margins.set(qn('w:' + key), str(edge))
        margins.set(qn('w:gutter'), '0')
        for name in ('cols', 'vAlign', 'pgNumType', 'titlePg', 'docGrid'):
            entry = page.find(qn('w:' + name))
            if entry is not None:
                page.remove(entry)
        _next_page(page)
        max_width, max_height = w - edge * 2 - 180, h - edge * 2 - (980 if caption is not None else 390)
        scale = min(max_width * 635 / img_w, max_height * 635 / img_h)
        for edge_name in ('distL', 'distR', 'distT', 'distB'):
            inline.set(edge_name, '0')
        for geometry in (extent, inner):
            geometry.set('cx', str(round(img_w * scale))); geometry.set('cy', str(round(img_h * scale)))
        para = Paragraph(node, document._body)
        para.alignment = WD_ALIGN_PARAGRAPH.LEFT
        fmt = para.paragraph_format
        # Explicit symmetric offset, rather than using paragraph alignment on
        # a run whose trailing paragraph mark can shift the inline picture.
        fmt.left_indent = Twips(max(0, round((w - edge * 2 - img_w * scale / 635) / 2)))
        fmt.right_indent = fmt.first_line_indent = Pt(0)
        fmt.space_before = fmt.space_after = Pt(0)
        fmt.page_break_before = False
        if caption is not None:
            cp = Paragraph(caption, document._body)
            cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            cp.paragraph_format.page_break_before = False
        lines, previous = _emptied_lines(node, forward=False)
        if previous is None or _closing(previous) is not None:
            _drop_lines(lines, node)
        else:
            before = deepcopy(settings)
            counter = before.find(qn('w:pgNumType'))
            if counter is not None:
                counter.attrib.pop(qn('w:start'), None)
            _next_page(before)
            node.addprevious(_break(before))
        padding = round((h - edge * 2 - img_h * scale / 635) / 2) - 20
        if caption is not None:
            padding -= 140
        if padding > 20:
            # Some Word renderers ignore section vAlign. This small bounded
            # line intentionally owns the offset on this image's new page.
            spacer = OxmlElement('w:p')
            spacing = OxmlElement('w:spacing')
            for key, value in {'before': '0', 'after': '0', 'line': str(padding), 'lineRule': 'exact'}.items():
                spacing.set(qn('w:' + key), value)
            spacer.get_or_add_pPr().append(spacing)
            node.addprevious(spacer)
        if original is not None:
            original.getparent().remove(original)
        if following is not None and following.tag == qn('w:sectPr'):
            body.replace(following, page)
        elif (following is not None and (end := _closing(following)) is not None
              and following.tag == qn('w:p') and list(following) == [following.pPr]):
            end.getparent().replace(end, page)
        elif following is not None:
            tail.addnext(_break(page))
        else:
            body.append(page)
        handled.add(node)
    return handled
