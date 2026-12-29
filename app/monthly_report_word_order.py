"""Leave what the report writer adds the way Word expects it in a file (#304).

Word keeps the settings of a paragraph, table, cell and page in one fixed order, before what they apply to, and
gives every picture and paragraph a number of its own. LibreOffice reads a file that breaks these rules; Word may
call it unreadable and offer to repair it. The writer adds settings and copies parts in many places, so all of it
is settled once, just before the file is saved. What an uploaded design brings along and the writer leaves alone
stays as it was.
"""
from itertools import count

from docx.oxml.ns import nsmap, qn
from lxml import etree

_SIDES = "top start left bottom end right between bar insideH insideV tl2br tr2bl"
_ORDER = {qn("w:" + kind): {qn("w:" + name): place for place, names in enumerate(order.split()) for name in names.split("|")}
          for kind, order in {
    "pPr": "pStyle keepNext keepLines pageBreakBefore framePr widowControl numPr suppressLineNumbers pBdr shd tabs "
           "suppressAutoHyphens kinsoku wordWrap overflowPunct topLinePunct autoSpaceDE autoSpaceDN bidi adjustRightInd "
           "snapToGrid spacing ind contextualSpacing mirrorIndents suppressOverlap jc textDirection textAlignment "
           "textboxTightWrap outlineLvl divId cnfStyle rPr sectPr pPrChange",
    "tblPr": "tblStyle tblpPr tblOverlap bidiVisual tblStyleRowBandSize tblStyleColBandSize tblW jc tblCellSpacing "
             "tblInd tblBorders shd tblLayout tblCellMar tblLook tblCaption tblDescription tblPrChange",
    "tcPr": "cnfStyle tcW gridSpan hMerge vMerge tcBorders shd noWrap tcMar textDirection tcFitText vAlign hideMark "
            "headers cellIns|cellDel|cellMerge tcPrChange",
    "sectPr": "headerReference|footerReference footnotePr endnotePr type pgSz pgMar paperSrc pgBorders lnNumType "
              "pgNumType cols formProt vAlign noEndnote titlePg textDirection bidi rtlGutter docGrid printerSettings "
              "sectPrChange",
    **dict.fromkeys(("pBdr", "tblBorders", "tcBorders", "tblCellMar", "tcMar"), _SIDES)}.items()}
# The settings of a paragraph, text, cell or row that stand behind some of what it holds.
_late = etree.XPath("//w:p/w:pPr[preceding-sibling::*] | //w:r/w:rPr[preceding-sibling::*] | //w:tc/w:tcPr[preceding-sibling::*]"
                    " | //w:tr/w:trPr[preceding-sibling::*[not(self::w:tblPrEx)]]", namespaces={"w": nsmap["w"]})
_PICTURE = qn("wp:docPr")
_W14 = "{http://schemas.microsoft.com/office/word/2010/wordml}"
_PARAGRAPH_ID, _TEXT_ID = _W14 + "paraId", _W14 + "textId"


def _roots(document):
    """The body, its headers and footers, and the other parts that are open for editing."""
    parts = (document.part, *(link.target_part for link in document.part.rels.values() if not link.is_external))
    return [part.element for part in parts if hasattr(part, "element")]


def _places(node):
    """Each setting's place in Word's order; one that Word's order does not name stays behind its neighbour."""
    order, place, places = _ORDER[node.tag], -1, []
    for setting in node:
        place = order.get(setting.tag, place)
        places.append(place)
    return places


def _misplaced(root):
    return [node for node in root.iter(*_ORDER) if (places := _places(node)) != sorted(places)]


def arrange(node):
    """Put one group of settings in Word's order."""
    for _, setting in sorted(zip(_places(node), list(node)), key=lambda pair: pair[0]):
        node.append(setting)


def _numbered(root):
    return [node for node in root.iter(qn("w:p"), qn("w:tr")) if node.get(_PARAGRAPH_ID)]


def design_marks(document):
    """What the design just opened holds in an order, or with numbers, of its own. Keep it for ``settle``."""
    roots = _roots(document)
    return ({node: list(node) for root in roots for node in _misplaced(root)},
            {node for root in roots for node in (*_late(root), *_numbered(root), *root.iter(_PICTURE))})


def settle(document, marks=({}, frozenset())):
    """Put the settings that were added in Word's order, and give copies their own numbers."""
    order, own = marks
    roots = _roots(document)
    for root in roots:
        for settings in _late(root):
            if settings not in own:
                owner = settings.getparent()
                owner.insert(len(owner.findall(qn("w:tblPrEx"))), settings)
        for node in _misplaced(root):
            if list(node) != order.get(node):
                arrange(node)
    pictures = [node for root in roots for node in root.iter(_PICTURE)]
    taken = {node.get("id") for node in pictures if node in own}
    free = (number for number in map(str, count(1)) if number not in taken)
    for node in pictures:
        if node not in own:
            if node.get("id") in taken:
                node.set("id", next(free))
            taken.add(node.get("id"))
    for root in roots:
        paragraphs = _numbered(root)
        taken = {node.get(_PARAGRAPH_ID) for node in paragraphs if node in own}
        for node in paragraphs:
            if node not in own:
                if node.get(_PARAGRAPH_ID) in taken:  # Word numbers it again by itself.
                    node.attrib.pop(_PARAGRAPH_ID)
                    node.attrib.pop(_TEXT_ID, None)
                else:
                    taken.add(node.get(_PARAGRAPH_ID))
