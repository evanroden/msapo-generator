"""Balance only proved, isolated current organization content in output copies.

Complex tables, mixed diagrams, authored captions, and uncertain page boundaries
retain their source layout. These changes never edit the saved design or assets.
"""
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Twips
from docx.text.paragraph import Paragraph


_CHART_HEADINGS = {
    'organizational chart', 'organization chart', 'organization and reporting lines',
}
_NONEMPTY = {qn('w:' + name) for name in (
    'drawing', 'pict', 'object', 'tab', 'sym', 'fldChar', 'instrText',
    'footnoteReference', 'endnoteReference', 'commentReference',
)}


def _active_page_break(node):
    if node.tag != qn('w:p'):
        return False
    flag = node.find('./' + qn('w:pPr') + '/' + qn('w:pageBreakBefore'))
    return flag is not None and flag.get(qn('w:val'), '1').casefold() not in {'0', 'off', 'false'}


def _empty_paragraph(node):
    return (node.tag == qn('w:p')
            and not any(item.tag in _NONEMPTY for item in node.iter())
            and not any(item.get(qn('w:type')) != 'page' for item in node.iter(qn('w:br')))
            and not any((item.text or '').strip() for item in node.iter(qn('w:t'))))


def _page_end_after(root):
    node = root.getnext()
    while node is not None:
        if node.tag == qn('w:sectPr'):
            return True  # Terminal body section, not a continuous mid-page break.
        if node.tag != qn('w:p'):
            return False
        if _active_page_break(node):
            return True
        if not _empty_paragraph(node):
            return False
        section = node.find('./' + qn('w:pPr') + '/' + qn('w:sectPr'))
        if section is not None:
            kind = section.find(qn('w:type'))
            return kind is None or kind.get(qn('w:val'), 'nextPage') in {'nextPage', 'oddPage', 'evenPage'}
        if any(br.get(qn('w:type')) == 'page' for br in node.iter(qn('w:br'))):
            return True
        node = node.getnext()
    return True


def _chart_start(root):
    """Prove the page starts with this image or its short recognized heading."""
    anchor, title = root, False
    previous = root.getprevious()
    if previous is not None and previous.tag == qn('w:p'):
        text = ''.join(item.text or '' for item in previous.iter(qn('w:t'))).strip().casefold()
        if text in _CHART_HEADINGS and not any(item.tag in _NONEMPTY for item in previous.iter()):
            anchor, title = previous, True
    if _active_page_break(anchor):
        return title
    node = anchor.getprevious()
    while node is not None:
        if node.tag == qn('w:sectPr'):
            return None
        if not _empty_paragraph(node):
            return None
        if _active_page_break(node):
            return title
        section = node.find('./' + qn('w:pPr') + '/' + qn('w:sectPr'))
        if section is not None:
            kind = section.find(qn('w:type'))
            return title if kind is None or kind.get(qn('w:val'), 'nextPage') in {'nextPage', 'oddPage', 'evenPage'} else None
        if any(br.get(qn('w:type')) == 'page' for br in node.iter(qn('w:br'))):
            return title
        node = node.getprevious()
    return title


def _geometry(plan, root):
    index = plan.owner.get(root)
    if index is None or not 0 <= index < len(plan.regions):
        return None
    properties = plan.regions[index].properties
    size, margin = properties.find(qn('w:pgSz')), properties.find(qn('w:pgMar'))
    if size is None or margin is None:
        return None
    columns = properties.find(qn('w:cols'))
    if columns is not None and (columns.get(qn('w:num'), '1') != '1'
                                or len(columns.findall(qn('w:col'))) > 1):
        return None
    try:
        width, height = int(size.get(qn('w:w'))), int(size.get(qn('w:h')))
        left, right, top, bottom = (int(margin.get(qn('w:' + side))) for side in ('left', 'right', 'top', 'bottom'))
    except (ValueError, TypeError):
        return None
    if min(width, height) <= 0 or min(left, right, top, bottom) < 0:
        return None
    if width <= left + right or height <= top + bottom:
        return None
    return width, height, left, right, top, bottom


def _center_chart(document, plan, root):
    if root.tag != qn('w:p') or root.find('.//' + qn('w:sectPr')) is not None:
        return
    if any((item.text or '').strip() for item in root.iter(qn('w:t'))):
        return
    frames = list(root.iter(qn('wp:inline')))
    if (len(frames) != 1 or next(root.iter(qn('wp:anchor')), None) is not None
            or len(list(root.iter(qn('a:blip')))) != 1
            or any(item.tag in _NONEMPTY - {qn('w:drawing')} or item.tag == qn('w:br')
                   for item in root.iter()) or not _page_end_after(root)):
        return
    titled = _chart_start(root)
    if titled is None:
        return
    geometry = _geometry(plan, root)
    extent = frames[0].find(qn('wp:extent'))
    if geometry is None or extent is None:
        return
    try:
        picture_width, picture_height = int(extent.get('cx')) // 635, int(extent.get('cy')) // 635
    except (ValueError, TypeError):
        return
    width, height, left, right, top, bottom = geometry
    heading = 480 if titled else 0  # Reserve 24 pt for the proven short heading.
    available = height - top - bottom - heading
    if min(picture_width, picture_height) <= 0 or picture_width > width - left - right or picture_height > available:
        return
    before = max(0, min((height - picture_height) // 2 - top - heading,
                        available - picture_height))
    paragraph = Paragraph(root, document._body)
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    paragraph.paragraph_format.left_indent = Twips((right - left) // 2)
    paragraph.paragraph_format.right_indent = Twips((left - right) // 2)
    paragraph.paragraph_format.first_line_indent = Twips(0)
    paragraph.paragraph_format.space_before = Twips(before)


def _center_contact_table(plan, table):
    """Use Word's page-centered floating layout for a short, isolated table."""
    if table.tag != qn('w:tbl') or not _page_end_after(table):
        return
    separator = table.getprevious()
    if (separator is None or not _empty_paragraph(separator) or not _active_page_break(separator)
            or separator.find('.//' + qn('w:sectPr')) is not None):
        return
    props, grid = table.find(qn('w:tblPr')), table.find(qn('w:tblGrid'))
    geometry = _geometry(plan, table)
    if props is None or grid is None or geometry is None or props.find(qn('w:tblpPr')) is not None:
        return
    rows = table.findall(qn('w:tr'))
    columns = grid.findall(qn('w:gridCol'))
    if not 2 <= len(rows) <= 6 or not 3 <= len(columns) <= 6:
        return
    try:
        widths = [int(column.get(qn('w:w'))) for column in columns]
    except (ValueError, TypeError):
        return
    if min(widths) < 1200 or sum(widths) > geometry[0] - 720:
        return
    if (next(table.iter(qn('w:vMerge')), None) is not None
            or next(table.iter(qn('w:gridSpan')), None) is not None):
        return
    for row in rows:
        cells = row.findall(qn('w:tc'))
        if len(cells) != len(columns):
            return
        for cell in cells:
            paragraphs = cell.findall(qn('w:p'))
            if len(paragraphs) != 1 or cell.find(qn('w:tbl')) is not None:
                return
            if any(item.tag in _NONEMPTY or item.tag == qn('w:br') for item in cell.iter()):
                return
            if sum(len(item.text or '') for item in cell.iter(qn('w:t'))) > 40:
                return
            for size in cell.iter(qn('w:sz')):
                try:
                    if int(size.get(qn('w:val'))) > 28:
                        return
                except (ValueError, TypeError):
                    return
        for row_height in row.iter(qn('w:trHeight')):
            try:
                if int(row_height.get(qn('w:val'))) > 700:
                    return
            except (ValueError, TypeError):
                return
    placement = OxmlElement('w:tblpPr')
    for name, value in {'vertAnchor': 'page', 'horzAnchor': 'page',
                        'tblpXSpec': 'center', 'tblpYSpec': 'center'}.items():
        placement.set(qn('w:' + name), value)
    style = props.find(qn('w:tblStyle'))
    props.insert(props.index(style) + 1 if style is not None else 0, placement)


def balance_organization(document, plan, diagrams, tables):
    """Apply only to exact current nodes that survived report assembly."""
    body = document.element.body
    for root in dict.fromkeys(diagrams):
        if root.getparent() is body:
            _center_chart(document, plan, root)
    for table in dict.fromkeys(tables):
        if table.getparent() is body:
            _center_contact_table(plan, table)
