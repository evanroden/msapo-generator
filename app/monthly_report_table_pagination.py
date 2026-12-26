"""Pagination for rebuilt current tables, not unchanged source-table geometry."""
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph


def keep_current_header_with_rows(table, *, keep_all_rows_intact=False):
    """The caller has supplied one explicit header and at least one data row."""
    rows = table.findall(qn('w:tr'))
    if len(rows) < 2:
        return
    for index, row in enumerate(rows):
        properties = row.get_or_add_trPr()
        # A one-row source prototype may mark every cloned data row as a header.
        for old in list(properties.findall(qn('w:tblHeader'))):
            properties.remove(old)
        if index == 0:
            header = OxmlElement('w:tblHeader')
            properties.insert_element_before(header, 'w:tblCellSpacing', 'w:jc', 'w:hidden',
                                             'w:ins', 'w:del', 'w:trPrChange')
        # The first data row must move intact with the header. Otherwise Writer
        # can carry an empty split fragment and leave nearly a whole page unused.
        if index <= 1 or keep_all_rows_intact:
            split = properties.find(qn('w:cantSplit'))
            if split is None:
                split = OxmlElement('w:cantSplit')
                properties.insert_element_before(split, 'w:trHeight', 'w:tblHeader',
                    'w:tblCellSpacing', 'w:jc', 'w:hidden', 'w:ins', 'w:del', 'w:trPrChange')
            split.set(qn('w:val'), '1')
        for node in row.iter(qn('w:p')):
            paragraph = Paragraph(node, None)
            # Explicit false also overrides a heading style inherited by data.
            # Otherwise one source header can keep the entire new table together.
            paragraph.paragraph_format.keep_with_next = index == 0
            if index == 0:
                paragraph.paragraph_format.keep_together = True


def keep_compact_final_rows_together(table, *, header_rows, usable_height_twips):
    """Keep a small final pair together when its generated geometry is bounded.

    This is for the generic report's freshly generated Capital tables. It does
    not change the source master or force long, merged, multiline, or unusually
    narrow rows together. A conservative height allowance includes the repeated
    headers and allows only half the page for the group.
    """
    rows = table.rows
    if header_rows < 1 or len(rows) < header_rows + 2 or usable_height_twips <= 0:
        return False
    grid = table._tbl.find(qn('w:tblGrid'))
    try:
        widths = tuple(int(col.get(qn('w:w'), '0')) for col in grid)
    except (TypeError, ValueError):
        return False
    if not widths or any(width <= 480 for width in widths):
        return False
    total = 0
    for row in (*rows[:header_rows], *rows[-2:]):
        cells = row.cells
        if len(cells) != len(widths) or len({cell._tc for cell in cells}) != len(cells):
            return False
        height = 0
        for cell, width in zip(cells, widths):
            if (cell._tc.find('./' + qn('w:tcPr') + '/' + qn('w:vMerge')) is not None
                    or len(cell.paragraphs) != 1):
                return False
            paragraph = cell.paragraphs[0]
            if (paragraph.paragraph_format.line_spacing is not None
                    or any(space is not None and space.twips > 80 for space in
                           (paragraph.paragraph_format.space_before, paragraph.paragraph_format.space_after))
                    or any(next(paragraph._p.iter(qn('w:' + tag)), None) is not None
                           for tag in ('drawing', 'pict', 'br', 'tab'))):
                return False
            value = paragraph.text
            if '\n' in value or '\t' in value:
                return False
            sizes = [run.font.size for run in paragraph.runs if run.text]
            if value and (not sizes or any(size is None or size.twips > 240 for size in sizes)):
                return False
            size = max((size.twips for size in sizes), default=200)
            # Reserve cell margins/padding, then assume 0.65 em per character
            # and 1.4 em line height. That still overestimates ordinary
            # wrapping at 7-12 pt (average glyphs are near 0.5 em), while no
            # longer refusing every wrapped recommendation row: the previous
            # half-width/one-em estimate left such pairs to spill a lone
            # final row onto its own page (#1641). The half-page cap below
            # remains the bound, and keep-with-next is soft if a renderer
            # still cannot fit the group.
            width_available = width - 480
            if width_available <= 0:
                return False
            lines = max(1, (len(value) * size * 13 + 20 * width_available - 1)
                        // (20 * width_available))
            height = max(height, 7 * size * lines // 5 + 240)
        if row.height is not None:
            height = max(height, row.height.twips)
        total += height
    if 2 * total > usable_height_twips:
        return False
    for cell in rows[-2].cells:
        for paragraph in cell.paragraphs:
            paragraph.paragraph_format.keep_with_next = True
    return True
