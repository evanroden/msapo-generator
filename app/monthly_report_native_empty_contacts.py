"""Omit redundant source-empty contact grids only beside populated current rows."""
import re
from docx.oxml.ns import qn
from app.monthly_report_model import ReportTable
from app.monthly_report_import import _text

_HEADERS = ('Facility', 'Role', 'Name', 'Phone', 'Email')
_REFERENCE = re.compile(r'docx:[0-9a-f]{64}:item-[0-9]{4,}')
_PLAIN = {qn('w:' + name) for name in (
    'tbl', 'tblPr', 'tblGrid', 'gridCol', 'tblStyle', 'tblW', 'tblLook',
    'tr', 'trPr', 'trHeight', 'tc', 'tcPr', 'tcW', 'vAlign',
    'p', 'pPr', 'r', 'rPr', 't', 'rFonts', 'b', 'bCs', 'i', 'iCs',
    'color', 'sz', 'szCs', 'spacing', 'ind', 'jc', 'cnfStyle', 'hideMark',
    'autoSpaceDE', 'autoSpaceDN', 'widowControl',
)}


def _plain(root):
    return all(n.tag in _PLAIN and all(
        key.startswith('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}')
        or key == qn('xml:space') for key in n.attrib) for n in root.iter())


def _style_signature(node):
    if node is None:
        return None
    return (node.tag, tuple(sorted(node.attrib.items())), (node.text or '').strip(),
            tuple(_style_signature(child) for child in node))


def _default_table_styles(raw_styles, operative_styles, *, grid=False):
    """Prove the effective default and, when used, the exact shipped grid."""
    from docx import Document
    defaults = Document().styles.element
    for root in (raw_styles, operative_styles):
        if root is None:
            return False
        effective = [n for n in root.findall(qn('w:style'))
                     if n.get(qn('w:type')) == 'table'
                     and n.get(qn('w:default'), '').lower() in ('1', 'true', 'on')]
        if len(effective) != 1 or effective[0].get(qn('w:styleId')) != 'TableNormal':
            return False
    for style_id in (('TableGrid', 'TableNormal') if grid else ('TableNormal',)):
        def matches(root):
            found = [n for n in root.findall(qn('w:style'))
                     if n.get(qn('w:styleId')) == style_id]
            expected = [n for n in defaults.findall(qn('w:style'))
                        if n.get(qn('w:styleId')) == style_id]
            return (len(found) == len(expected) == 1
                    and _style_signature(found[0]) == _style_signature(expected[0]))
        if not matches(raw_styles) or not matches(operative_styles):
            return False
    return True


def _default_grid_styles(raw_styles, operative_styles):
    return _default_table_styles(raw_styles, operative_styles, grid=True)


def redundant_contact_headers(draft, native_tables, original, source_path, *, source_digest,
                              operative_styles):
    """Return exact saved entries and physical source roots, without mutating either.

    Earlier source hashes are not treated as current source proofs. They qualify
    only as plain empty saved schema entries, paired with a current plain source
    header and populated canonical rows. Intentional manual/custom grids do not.
    """
    block = next((b for b in draft.blocks if b.key == 'contact_matrix'), None)
    if block is None or block.source == 'Omit' or not block.rows:
        return frozenset(), ()
    from app.monthly_report_import import _package
    from app.monthly_report_xml_parser import parse_xml
    with _package(source_path) as archive:
        raw = list(parse_xml(archive.read('word/document.xml')).find(qn('w:body')))
        raw_styles = (parse_xml(archive.read('word/styles.xml'))
                      if 'word/styles.xml' in archive.namelist() else None)
    if not _default_table_styles(raw_styles, operative_styles):
        return frozenset(), ()
    default_grid = None
    roots = []
    current_refs = set()
    for table in block.extra_tables:
        item = native_tables.get(table.reference)
        if (type(table) is not ReportTable or table.rows or table.columns != _HEADERS
                or table.reference not in block.references or item is None
                or item.section != 'organization' or item.suggested_slot != 'contact_matrix'
                or item.rows != (_HEADERS,) or not 1 <= item.position <= len(original)):
            continue
        root = original[item.position - 1]
        if (item.position > len(raw)
                or not _plain(raw[item.position - 1])
                or len(raw[item.position - 1].findall(qn('w:tr'))) != 1
                or tuple(_text(c).strip() for c in raw[item.position - 1].findall(
                    qn('w:tr') + '/' + qn('w:tc'))) != _HEADERS):
            continue
        if (root.tag != qn('w:tbl') or not _plain(root)
                or len(root.findall(qn('w:tr'))) != 1):
            continue
        style_ids = [n.get(qn('w:val')) for candidate in (raw[item.position - 1], root)
                     for n in candidate.iter(qn('w:tblStyle'))]
        if any(style not in ('TableNormal', 'TableGrid', None) for style in style_ids):
            continue
        if 'TableGrid' in style_ids:
            if default_grid is None:
                default_grid = _default_grid_styles(raw_styles, operative_styles)
            if not default_grid:
                continue
        cells = root.findall(qn('w:tr'))[0].findall(qn('w:tc'))
        if len(cells) != 5 or tuple(_text(c).strip() for c in cells) != _HEADERS:
            continue
        current_refs.add(table.reference)
        roots.append(root)
    if not current_refs:
        return frozenset(), ()
    suppressed = frozenset(t.reference for t in block.extra_tables
        if type(t) is ReportTable and not t.rows and t.columns == _HEADERS
        and t.reference in block.references and _REFERENCE.fullmatch(t.reference)
        and (t.reference in current_refs or not t.reference.startswith(f'docx:{source_digest}:')))
    return suppressed, tuple(roots)


def remove_unused_contact_headers(roots, body, pages):
    for root in roots:
        if (root.getparent() is body and root not in pages.live
                and root not in pages.support and root not in pages.headings
                and _plain(root)):
            body.remove(root)
