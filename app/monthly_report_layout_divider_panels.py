"""Preserve only explicitly tagged, empty master geometry; never source tables."""
from docx.oxml.ns import qn
import re

_ALLOWED = {qn('w:' + name) for name in (
    'tbl', 'tblPr', 'tblW', 'tblCaption', 'jc', 'tblLayout', 'tblLook',
    'tblGrid', 'gridCol', 'tr', 'trPr', 'trHeight', 'cantSplit', 'tc',
    'tcPr', 'tcW', 'shd', 'vAlign', 'p', 'pPr', 'spacing', 'r', 'rPr',
    'rFonts', 'b', 'color', 'sz', 'szCs')}
_COLORS = {'D5EB45', 'D4E6DF', '557F7F', 'E9EEEC'}
_MARKER = 'Monthly section divider panel'
_NUM = r'[0-9]{1,5}'
_ATTRS = {
    'tblW': {'type': r'auto|dxa', 'w': _NUM}, 'tblCaption': {'val': _MARKER},
    'jc': {'val': r'center|left|right'}, 'tblLayout': {'type': 'fixed'},
    'tblLook': {**dict.fromkeys(('firstColumn', 'lastColumn', 'firstRow', 'lastRow',
                                'noHBand', 'noVBand'), r'[01]'), 'val': r'[0-9A-F]{4}'},
    'gridCol': {'w': _NUM}, 'trHeight': {'val': _NUM, 'hRule': r'atLeast|exact'},
    'cantSplit': {'val': r'[01]'}, 'tcW': {'type': 'dxa', 'w': _NUM},
    'shd': {'fill': '|'.join(sorted(_COLORS)), 'val': r'clear|solid'},
    'vAlign': {'val': r'center|top|bottom'}, 'spacing': {'before': _NUM, 'after': _NUM},
    'rFonts': dict.fromkeys(('ascii', 'hAnsi'), 'Arial|Calibri'), 'b': {'val': r'[01]'},
    'color': {'val': r'[0-9A-F]{6}'}, 'sz': {'val': _NUM}, 'szCs': {'val': _NUM},
}
_ATTR_PATTERNS = {qn('w:' + name): {qn('w:' + key): re.compile(pattern) for key, pattern in allowed.items()}
                  for name, allowed in _ATTRS.items()}


def layout_only_divider_panel(node):
    """A deliberately tagged shaded panel, incapable of carrying report data."""
    if node.tag != qn('w:tbl'):
        return False
    for descendant in node.iter():
        if descendant.tag not in _ALLOWED or (descendant.text or '').strip():
            return False
        allowed = _ATTR_PATTERNS.get(descendant.tag, {})
        if any(attr not in allowed or not allowed[attr].fullmatch(value)
               for attr, value in descendant.attrib.items()):
            return False
    marker = node.find('./' + qn('w:tblPr') + '/' + qn('w:tblCaption'))
    if marker is None or marker.get(qn('w:val')) != _MARKER:
        return False
    rows = node.findall(qn('w:tr'))
    if len(rows) != 1 or not 1 <= len(rows[0].findall(qn('w:tc'))) <= 3:
        return False
    colors = [n.get(qn('w:fill')) for n in node.iter(qn('w:shd'))]
    height = rows[0].find('./' + qn('w:trPr') + '/' + qn('w:trHeight'))
    try:
        return bool(colors) and all(c in _COLORS for c in colors) and 200 <= int(height.get(qn('w:val'))) <= 9200
    except (TypeError, ValueError, AttributeError):
        return False
