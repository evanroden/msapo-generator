"""Suppress only a proved-empty repeated source-table header in native output.

A header-only extra table is dropped only when all of these hold:
- the reviewed table has no data rows (proved empty at the data level), and
- its columns exactly duplicate a table emitted populated in the same block
  (proved repeat: the header already appears with data), and
- the source table element is plain routine header markup: no merged cells,
  bookmarks, shading, images, fields, nested tables or section boundaries.

Populated tables are never touched. A populated table's page-repeat header
(`w:tblHeader` rows repeated by Word across pages) is untouched: this only
removes a *separate* header-only table, never a row of a populated table.
Tables with merged cells, bookmarks, shading or any non-text content are
retained, as are header-only tables with no populated duplicate in the block
(the sole-header / zero-contact case is handled elsewhere).
"""
from docx.oxml.ns import qn

from app.monthly_report_import import _text

# Routine header markup only. `w:tblHeader` and the pagination hints the
# renderer itself adds (`w:cantSplit`, `w:keepNext`, `w:keepLines`) are
# ordinary header geometry, not proof of intentional standalone repetition:
# every populated contact table the renderer emits carries them. Deliberately
# absent, each a reason to retain: merged cells (`w:gridSpan`, `w:hMerge`,
# `w:vMerge`), shading (`w:shd`), bookmarks, images, fields, nested tables
# and section boundaries.
_PLAIN = {qn('w:' + name) for name in (
    'tbl', 'tblPr', 'tblGrid', 'gridCol', 'tblStyle', 'tblW', 'tblLook',
    'tr', 'trPr', 'trHeight', 'tblHeader', 'cantSplit',
    'tc', 'tcPr', 'tcW', 'vAlign',
    'p', 'pPr', 'r', 'rPr', 't', 'rFonts', 'b', 'bCs', 'i', 'iCs',
    'color', 'sz', 'szCs', 'spacing', 'ind', 'jc', 'cnfStyle', 'hideMark',
    'autoSpaceDE', 'autoSpaceDN', 'widowControl', 'keepNext', 'keepLines',
)}


def proved_plain_header(element, columns):
    """True when `element` is a plain table whose first row is exactly `columns`.

    Emptiness is proved at the reviewed-data level by the caller (the table
    has no rows); this only proves the element is a plain header carrier.
    A table with any merged cell, bookmark, shading, image, field, nested
    table or section boundary is not plain and is retained.
    """
    if element.tag != qn('w:tbl'):
        return False
    if any(node.tag not in _PLAIN for node in element.iter()):
        return False
    rows = element.findall(qn('w:tr'))
    if not rows:
        return False
    return tuple(_text(cell).strip() for cell in rows[0].findall(qn('w:tc'))) == tuple(
        value.strip() for value in columns)


# A paragraph that only carries pagination: plain formatting plus page
# breaks. Bookmarks, fields, drawings and section boundaries are absent,
# each a reason to retain the break.
_BREAK_PLAIN = {qn('w:' + name) for name in (
    'p', 'pPr', 'pStyle', 'r', 'rPr', 't', 'rFonts', 'b', 'bCs', 'i', 'iCs',
    'color', 'sz', 'szCs', 'spacing', 'ind', 'jc', 'keepNext', 'keepLines',
    'contextualSpacing', 'caps', 'smallCaps', 'u', 'lang', 'noProof',
    'widowControl', 'numPr', 'numId', 'ilvl', 'br', 'lastRenderedPageBreak',
)}


def _plain_paragraph(element):
    return (element is not None and element.tag == qn('w:p')
            and all(node.tag in _BREAK_PLAIN for node in element.iter())
            and not _text(element).strip())


def remove_terminal_page_break(anchor, protected):
    """Drop the break that only started a just-removed terminal header page.

    When a proved-empty repeated header table is removed from the document
    tail, the explicit page break that introduced its page would otherwise
    leave a blank terminal page. Remove that single break only when the
    paragraph holding it is plain break-only markup, nothing but plain
    empty paragraphs and the terminal section boundary followed the table,
    and the break paragraph carries no live/support/heading proof.
    """
    previous = anchor.getprevious()
    if not _plain_paragraph(previous) or previous in protected:
        return
    following = anchor.getnext()
    while following is not None and following.tag != qn('w:sectPr'):
        if not _plain_paragraph(following) or following in protected:
            return
        following = following.getnext()
    breaks = list(previous.iter(qn('w:br')))
    if len(breaks) == 1 and breaks[0].get(qn('w:type')) == 'page':
        # The paragraph carried only this break; it goes with its page.
        previous.getparent().remove(previous)
