"""Resolve a proved cover title/client-logo collision on the output copy only.

The client logo stays within its own original rectangle, so the repair cannot
encroach on other cover furniture. Unproved/alternate geometry is left intact.
"""
from __future__ import annotations

from docx.oxml.ns import qn

_MC = '{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent'
_EMU_PER_PT = 12700
_GAP = 6 * _EMU_PER_PT


def _page_box(frame):
    if frame is None or frame.tag != qn('wp:anchor'):
        return None
    if frame.get('simplePos', '0') not in ('0', 'false'):
        return None
    if any(node.tag == _MC for node in frame.iterancestors()):
        return None
    horizontal = frame.find(qn('wp:positionH'))
    vertical = frame.find(qn('wp:positionV'))
    extent = frame.find(qn('wp:extent'))
    if (horizontal is None or vertical is None or extent is None
            or horizontal.get('relativeFrom') != 'page' or vertical.get('relativeFrom') != 'page'):
        return None
    xnode, ynode = horizontal.find(qn('wp:posOffset')), vertical.find(qn('wp:posOffset'))
    try:
        x, y = int(xnode.text), int(ynode.text)
        width, height = int(extent.get('cx')), int(extent.get('cy'))
    except (AttributeError, TypeError, ValueError):
        return None
    if min(x, y) < 0 or min(width, height) <= 0:
        return None
    return (x, y, x + width, y + height), xnode, ynode, extent


def _intersects(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _title_frame(cover_roots, title):
    frames = set()
    for root in cover_roots:
        for paragraph in root.iter(qn('w:p')):
            if ''.join(node.text or '' for node in paragraph.iter(qn('w:t'))).strip() != title:
                continue
            textbox = next((node for node in paragraph.iterancestors() if node.tag == qn('w:txbxContent')), None)
            frame = next((node for node in textbox.iterancestors() if node.tag == qn('wp:anchor')), None) if textbox is not None else None
            if frame is not None:
                frames.add(frame)
    return next(iter(frames)) if len(frames) == 1 else None


def _picture_frame(node):
    frame = next((parent for parent in node.iterancestors() if parent.tag == qn('wp:anchor')), None)
    if frame is None or len(list(frame.iter(qn('a:blip')))) != 1:
        return None
    if (next(frame.iter(qn('a:srcRect')), None) is not None
            or next(frame.iter(qn('a:grpSpPr')), None) is not None
            or next(frame.iter(qn('a:effectLst')), None) is not None):
        return None
    effect = frame.find(qn('wp:effectExtent'))
    if effect is not None and any(effect.get(side, '0') != '0' for side in ('l', 'r', 't', 'b')):
        return None
    transform = frame.find('.//' + qn('pic:spPr') + '/' + qn('a:xfrm'))
    inner = transform.find(qn('a:ext')) if transform is not None else None
    offset = transform.find(qn('a:off')) if transform is not None else None
    if (inner is None or any(transform.get(name) not in (None, '0', 'false') for name in ('rot', 'flipH', 'flipV'))
            or offset is not None and any(offset.get(axis, '0') != '0' for axis in ('x', 'y'))):
        return None
    return frame, inner


def avoid_cover_logo_collision(cover_roots, client_logo_nodes, title):
    """Shrink/reposition only a proved current client mark inside its old box."""
    if not isinstance(title, str) or not title.strip():
        return False
    title_frame = _title_frame(cover_roots, title.strip())
    title_geometry = _page_box(title_frame)
    if title_geometry is None:
        return False
    title_box = title_geometry[0]
    changed = False
    for node in dict.fromkeys(client_logo_nodes):
        picture = _picture_frame(node)
        if picture is None:
            continue
        frame, inner = picture
        geometry = _page_box(frame)
        if geometry is None or frame is title_frame:
            continue
        box, xnode, ynode, extent = geometry
        if not _intersects(box, title_box) or inner.get('cx') != extent.get('cx') or inner.get('cy') != extent.get('cy'):
            continue
        x0, y0, x1, y1 = box
        tx0, ty0, tx1, ty1 = title_box
        regions = ((max(x0, tx1 + _GAP), y0, x1, y1),
                   (x0, y0, min(x1, tx0 - _GAP), y1),
                   (x0, max(y0, ty1 + _GAP), x1, y1),
                   (x0, y0, x1, min(y1, ty0 - _GAP)))
        width, height = x1 - x0, y1 - y0
        options = []
        for left, top, right, bottom in regions:
            if right <= left or bottom <= top:
                continue
            scale = min(1.0, (right - left) / width, (bottom - top) / height)
            new_width, new_height = int(width * scale), int(height * scale)
            if scale < .5 or new_width < 36 * _EMU_PER_PT or new_height < 18 * _EMU_PER_PT:
                continue
            x = left + (right - left - new_width) // 2
            y = top + (bottom - top - new_height) // 2
            proposed = (x, y, x + new_width, y + new_height)
            if not _intersects(proposed, title_box):
                options.append((scale, proposed))
        if not options:
            continue
        _, (x, y, right, bottom) = max(options, key=lambda item: item[0])
        xnode.text, ynode.text = str(x), str(y)
        for target in (extent, inner):
            target.set('cx', str(right - x))
            target.set('cy', str(bottom - y))
        changed = True
    return changed
