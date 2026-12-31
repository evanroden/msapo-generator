"""Keep two different report tables from joining into one (#1780 item 1).

Word joins tables that touch, with no paragraph between them, into a single
table. When the second table has another column layout (the covered-asset
list straight after a three-column Capital Renewal table), Word lays its rows
out on the first table's columns and they print as empty rows. A small empty
paragraph between such tables keeps each one whole. Tables with the same
column count (a headerless continuation of the table above) still join.
"""
from docx.oxml import OxmlElement
from docx.oxml.ns import qn


def _columns(table):
    grid = table.find(qn("w:tblGrid"))
    if grid is not None and len(grid.findall(qn("w:gridCol"))):
        return len(grid.findall(qn("w:gridCol")))
    row = table.find(qn("w:tr"))
    return 0 if row is None else len(row.findall(qn("w:tc")))


def _spacer():
    paragraph = OxmlElement("w:p")
    properties = OxmlElement("w:pPr")
    spacing = OxmlElement("w:spacing")
    for key, value in {"before": "0", "after": "0", "line": "120", "lineRule": "exact"}.items():
        spacing.set(qn("w:" + key), value)
    properties.append(spacing)
    paragraph.append(properties)
    return paragraph


def separate_adjacent_tables(body) -> int:
    """Insert a spacer between touching body tables whose columns differ."""
    added = 0
    for table in list(body.iterchildren(qn("w:tbl"))):
        following = table.getnext()
        if following is not None and following.tag == qn("w:tbl") and _columns(table) != _columns(following):
            table.addnext(_spacer())
            added += 1
    return added
