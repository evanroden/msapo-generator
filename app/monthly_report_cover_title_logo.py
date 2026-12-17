"""Reserve a proved client-logo column in a native cover's title frame.

Only a single, matching DrawingML/VML pair sharing the same cover paragraph
is supported. The logo and source design remain untouched. Unknown geometry
or unmeasurable text is left for review rather than guessed.
"""
from __future__ import annotations

import math
import re

from docx.oxml import OxmlElement
from docx.oxml.ns import qn

_MC = '{http://schemas.openxmlformats.org/markup-compatibility/2006}'
_V = '{urn:schemas-microsoft-com:vml}'
_EMU_PER_PT = 12700
_GAP_PT = 8


def _own_text(paragraph):
    return ''.join(node.text or '' for node in paragraph.iter(qn('w:t'))
                   if next((p for p in node.iterancestors() if p.tag == qn('w:p')), None)
                   is paragraph).strip()


def _style(shape):
    result = {}
    for item in (shape.get('style') or '').split(';'):
        if ':' not in item:
            continue
        key, value = (part.strip().casefold() for part in item.split(':', 1))
        # Some Office-authored shapes repeat identical positioning defaults.
        # Conflicting duplicates have ambiguous effective geometry.
        if key in result and result[key] != value:
            return None
        result[key] = value
    return result


def _points(value):
    match = re.fullmatch(r'(-?\d+(?:\.\d+)?)pt', value or '')
    return float(match.group(1)) if match else None


def _pair(wrapper, horizontal, vertical):
    if [child.tag for child in wrapper] != [_MC + 'Choice', _MC + 'Fallback']:
        return None
    choice, fallback = wrapper
    anchors = list(choice.iter(qn('wp:anchor')))
    shapes = list(fallback.iter(_V + 'shape'))
    if len(anchors) != 1 or len(shapes) != 1:
        return None
    anchor, shape = anchors[0], shapes[0]
    if anchor.get('simplePos', '0') not in ('0', 'false'):
        return None
    h, v, extent = (anchor.find(qn('wp:' + name))
                    for name in ('positionH', 'positionV', 'extent'))
    if h is None or v is None or extent is None:
        return None
    if h.get('relativeFrom') != horizontal or v.get('relativeFrom') != vertical:
        return None
    try:
        x = int(h.find(qn('wp:posOffset')).text) / _EMU_PER_PT
        y = int(v.find(qn('wp:posOffset')).text) / _EMU_PER_PT
        width = int(extent.get('cx')) / _EMU_PER_PT
        height = int(extent.get('cy')) / _EMU_PER_PT
    except (AttributeError, TypeError, ValueError):
        return None
    style = _style(shape)
    if not style or min(x, y) < 0 or min(width, height) <= 0:
        return None
    expected_h = 'page' if horizontal == 'page' else 'text'
    expected_v = 'page' if vertical == 'page' else 'text'
    if (style.get('position') != 'absolute'
            or style.get('mso-position-horizontal-relative') != expected_h
            or style.get('mso-position-vertical-relative') != expected_v):
        return None
    values = [_points(style.get(key)) for key in ('margin-left', 'margin-top', 'width', 'height')]
    if any(value is None for value in values):
        return None
    if any(abs(a - b) > 1 for a, b in zip(values, (x, y, width, height))):
        return None
    return anchor, (x, y, width, height)


def _single_nonnegative_column(root):
    body = root.getparent()
    if body is None or body.tag != qn('w:body'):
        return False
    section = None
    children = list(body)
    for child in children[children.index(root):]:
        section = child if child.tag == qn('w:sectPr') else child.find(
            qn('w:pPr') + '/' + qn('w:sectPr'))
        if section is not None:
            break
    if section is None or section.find(qn('w:bidi')) is not None:
        return False
    columns = section.find(qn('w:cols'))
    margin = section.find(qn('w:pgMar'))
    try:
        count = int(columns.get(qn('w:num'), '1')) if columns is not None else 1
        left = int(margin.get(qn('w:left'), '1440')) if margin is not None else 1440
        gutter = int(margin.get(qn('w:gutter'), '0')) if margin is not None else 0
    except ValueError:
        return False
    return count == 1 and left >= 0 and gutter >= 0


def reserve_title_for_client_logo(cover_roots, client_logo_nodes, title, *,
                                  widths, can_fit, fit):
    """Fit both title branches left of the selected column-relative logo.

    ``widths`` and ``fit`` are the native renderer's existing typography
    routines. The column origin must be at or to the right of the page edge;
    using its offset alone reserves a conservative strip even with margins.
    """
    if not title or not client_logo_nodes:
        return False
    selected = set(client_logo_nodes)
    for root in cover_roots:
        wrappers = list(root.iter(_MC + 'AlternateContent'))
        logos = [wrapper for wrapper in wrappers if any(node in selected for node in wrapper.iter())]
        if len(logos) != 1:
            continue
        logo = logos[0]
        logo_pair = _pair(logo, 'column', 'paragraph')
        if logo_pair is None:
            continue
        titles = []
        for wrapper in wrappers:
            if wrapper is logo:
                continue
            pair = _pair(wrapper, 'page', 'page')
            if pair is None:
                continue
            paragraphs = [[p for p in branch.iter(qn('w:p')) if _own_text(p) == title]
                          for branch in wrapper]
            if len(paragraphs) == 2 and all(len(items) == 1 for items in paragraphs):
                titles.append((pair, [items[0] for items in paragraphs]))
        if len(titles) != 1:
            continue
        (anchor, title_box), paragraphs = titles[0]
        # Both drawings must belong directly to the same body paragraph. A
        # nested shape or table does not establish a page-column coordinate.
        title_parent = next((p for p in anchor.iterancestors() if p.tag == qn('w:p')), None)
        logo_parent = next((p for p in logo_pair[0].iterancestors() if p.tag == qn('w:p')), None)
        if title_parent is not root or logo_parent is not root or not _single_nonnegative_column(root):
            continue
        body_pr = next((n for n in anchor.iter()
                        if n.tag in ('{http://schemas.microsoft.com/office/word/2010/wordprocessingShape}bodyPr',
                                     qn('a:bodyPr'))), None)
        try:
            inset = int(body_pr.get('lIns', '91440')) / _EMU_PER_PT if body_pr is not None else 7.2
        except ValueError:
            continue
        requests = []
        for paragraph in paragraphs:
            current = widths(paragraph)
            props = paragraph.find(qn('w:pPr'))
            ind = props.find(qn('w:ind')) if props is not None else None
            try:
                left = int(ind.get(qn('w:left'), ind.get(qn('w:start'), '0'))) / 20 if ind is not None else 0
                first = int(ind.get(qn('w:firstLine'), '0')) / 20 if ind is not None else 0
                right = int(ind.get(qn('w:right'), ind.get(qn('w:end'), '0'))) if ind is not None else 0
            except ValueError:
                break
            allowed = logo_pair[1][0] - title_box[0] - inset - max(0, left) - max(0, first) - _GAP_PT
            if current is None or allowed < 72 or not can_fit(paragraph, title, allowed):
                break
            extra = max(0, math.ceil((max(current) - allowed) * 20))
            requests.append((paragraph, right + extra, extra))
        else:
            if not any(extra for _, _, extra in requests):
                return False
            for paragraph, right, _ in requests:
                props = paragraph.get_or_add_pPr()
                ind = props.find(qn('w:ind'))
                if ind is None:
                    ind = OxmlElement('w:ind')
                    props.append(ind)
                ind.set(qn('w:right'), str(right))
                fit(paragraph, title)
            return True
    return False
