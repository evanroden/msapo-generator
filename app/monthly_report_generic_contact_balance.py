"""Balance simple, isolated contact tables in the built-in report design."""

import re

from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.monthly_report_native_organization_balance import (
    _NONEMPTY, _active_page_break, _bounded_contact_height, _emitted_geometry,
    _emitted_section_properties, _empty_paragraph, _heading_budget,
    _page_end_after, _paragraph_budget, _proved_table_widths,
)


def _new_page_section(properties):
    if properties is None:
        return False
    kind = properties.find(qn('w:type'))
    return kind is None or kind.get(qn('w:val')) == 'nextPage'


def _starts_page(heading):
    if _active_page_break(heading):
        return True
    before = heading.getprevious()
    return bool(before is not None and _empty_paragraph(before)
                and before.find('./' + qn('w:pPr') + '/' + qn('w:sectPr')) is not None
                and _new_page_section(_emitted_section_properties(heading)))


def _ends_page(table):
    if _page_end_after(table):
        return True
    after = table.getnext()
    return bool(after is not None and _empty_paragraph(after)
                and after.find('./' + qn('w:pPr') + '/' + qn('w:sectPr')) is not None
                and _new_page_section(_emitted_section_properties(after)))


def center_contact_table(document, heading, table):
    """Center only a short current table proven to occupy its own page.

    The exact heading and table are supplied by the generic assembler; notes,
    captions, merged cells, other page content, and uncertain styles stay in
    normal flow. The original design and the contact values are never changed.
    """
    root, title = table._tbl, heading._p
    if (root.getparent() is not document.element.body or root.getprevious() is not title
            or not _starts_page(title) or not _ends_page(root)):
        return
    props, grid = root.find(qn('w:tblPr')), root.find(qn('w:tblGrid'))
    geometry = _emitted_geometry(root)
    if props is None or grid is None or geometry is None or props.find(qn('w:tblpPr')) is not None:
        return
    rows, columns = root.findall(qn('w:tr')), grid.findall(qn('w:gridCol'))
    if not 2 <= len(rows) <= 6 or not 3 <= len(columns) <= 6:
        return
    try:
        widths = [int(column.get(qn('w:w'))) for column in columns]
    except (TypeError, ValueError):
        return
    body_width = geometry[0] - geometry[2] - geometry[3]
    if min(widths) < 1200 or sum(widths) > body_width:
        return
    if (next(root.iter(qn('w:vMerge')), None) is not None
            or next(root.iter(qn('w:gridSpan')), None) is not None):
        return
    for row in rows:
        cells = row.findall(qn('w:tc'))
        if len(cells) != len(columns):
            return
        for cell in cells:
            if len(cell.findall(qn('w:p'))) != 1 or cell.find(qn('w:tbl')) is not None:
                return
            if any(item.tag in _NONEMPTY or item.tag == qn('w:br') for item in cell.iter()):
                return
            if sum(len(item.text or '') for item in cell.iter(qn('w:t'))) > 40:
                return
        try:
            if any(int(height.get(qn('w:val'))) > 700 for height in row.iter(qn('w:trHeight'))):
                return
        except (TypeError, ValueError):
            return
    heading_height = _heading_budget(document, root, body_width)
    if (heading_height is None and heading.style.style_id == 'Heading1'
            and re.fullmatch(r'[0-9]{1,2}\. (?:Organizational Chart|Organization contacts)', heading.text)):
        # The standard section heading is larger than a facility subheading.
        # Budget two complete lines, even though it normally occupies one.
        metrics = _paragraph_budget(document, title, body_width, max_font=480, max_lines=2)
        heading_height = metrics[0] if metrics is not None else None
    if (heading_height is None or not _proved_table_widths(props, rows, widths, body_width)
            or not _bounded_contact_height(document, root, rows, widths, geometry,
                                           generic=True, heading=heading_height)):
        return
    placement = OxmlElement('w:tblpPr')
    for name, value in {'vertAnchor': 'margin', 'horzAnchor': 'margin',
                        'tblpXSpec': 'center', 'tblpYSpec': 'center'}.items():
        placement.set(qn('w:' + name), value)
    style = props.find(qn('w:tblStyle'))
    props.insert(props.index(style) + 1 if style is not None else 0, placement)
