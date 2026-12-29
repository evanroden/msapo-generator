"""What Word insists on in a report file, beyond what LibreOffice needs (#304).

Word calls a file that breaks these rules unreadable, or offers to repair it. They come from the published file
standard (ISO/IEC 29500). ``conftest`` holds every report that a test builds against them, so a failed test names
the rule in these words.
"""
from collections import Counter
from io import BytesIO
from posixpath import basename, dirname, join, normpath
from zipfile import ZipFile

from docx.oxml.ns import nsmap, qn
from lxml import etree

from app.monthly_report_word_order import _misplaced

_NAMES = {**{prefix: nsmap[prefix] for prefix in ("w", "r", "wp")},
          "w14": "http://schemas.microsoft.com/office/word/2010/wordml"}
_VALUED = {qn("w:zoom"): qn("w:percent"), **dict.fromkeys(map(qn, (
    "w:shd w:pStyle w:rStyle w:tblStyle w:numId w:ilvl w:outlineLvl w:gridSpan w:jc w:sz w:szCs w:color w:vertAlign "
    "w:highlight").split()), qn("w:val"))}


def _path(*choices):
    return etree.XPath(" | ".join(choices), namespaces=_NAMES)


# What each rule finds is wrong.
_RULES = {
    "settings that do not come first": _path(
        *(f"//w:{kind}/w:{kind}Pr[preceding-sibling::*]" for kind in ("p", "r", "tc")),
        "//w:tr/w:trPr[preceding-sibling::w:tc]", "//w:tbl/w:tblPr[preceding-sibling::w:tr]"),
    "a table cell that does not end with a paragraph": _path("//w:tc[not(*[self::w:p or self::w:tbl][last()][self::w:p])]"),
    "a table row without cells": _path("//w:tr[not(.//w:tc)]"),
    "a table without rows or column widths": _path("//w:tbl[not(w:tblGrid) or not(.//w:tr)]"),
    "a paragraph or table in the wrong place": _path(
        *(f"//w:{outer}/w:{inner}" for outer in ("p", "r", "tr", "tbl") for inner in ("p", "tbl"))),
    "two headers or footers of one kind": _path(*(
        f"//w:{kind}Reference[@w:type = preceding-sibling::w:{kind}Reference/@w:type]" for kind in ("header", "footer"))),
    "page settings inside a cell, text box, header or footer": _path(
        "//w:sectPr[ancestor::w:tc or ancestor::w:txbxContent or ancestor::w:hdr or ancestor::w:ftr]"),
}
_LINKS, _PICTURES = _path("//@r:*"), _path("//wp:docPr/@id")
_ONCE = {"paragraph": _path("//@w14:paraId"), "bookmark": _path("//w:bookmarkStart/@w:id"),
         "bookmark name": _path("//w:bookmarkStart/@w:name")}
_ENDS, _FIELDS = _path("//w:bookmarkEnd/@w:id"), _path("//w:fldChar/@w:fldCharType")


def _rules(stories):
    """The rules that these parts break. ``stories`` holds each part's content and its known links."""
    found, pictures = set(), []
    for root, links in stories:
        if _misplaced(root):
            found.add("settings out of order")
        if any(node.get(_VALUED[node.tag]) is None for node in root.iter(*_VALUED)):
            found.add("a setting without its value")
        found |= {rule for rule, wrong in _RULES.items() if wrong(root)}
        found |= {f"a {kind} used twice" for kind, path in _ONCE.items() if len(used := path(root)) != len(set(used))}
        if set(_ONCE["bookmark"](root)) != set(_ENDS(root)):
            found.add("a bookmark without both ends")
        if (fields := Counter(_FIELDS(root)))["begin"] != fields["end"]:
            found.add("a field that is not closed")
        if not links >= {link for link in _LINKS(root) if link}:
            found.add("something that is not in the file")
        pictures += _PICTURES(root)
    if len(pictures) != len(set(pictures)):
        found.add("a picture number used twice")
    return found


def of_design(document):
    """The rules that a design breaks by itself, as it was just opened."""
    parts = [document.part, *(link.target_part for link in document.part.rels.values() if not link.is_external)]
    return _rules([(part.element if hasattr(part, "element") else etree.fromstring(part.blob), set(part.rels))
                   for part in parts if part.partname.startswith("/word/") and part.partname.endswith(".xml")])


def of_file(raw):
    """The rules that a finished file breaks."""
    with ZipFile(BytesIO(raw)) as package:
        names = package.namelist()
        files = {name: etree.fromstring(package.read(name)) for name in names if name.endswith((".xml", ".rels"))}
    found, links = set(), {}
    if len(names) != len({name.lower() for name in names}):
        found.add("two parts of one name")
    for name in [name for name in files if name.endswith(".rels")]:
        owner = normpath(join(dirname(name), "..", basename(name)[:-5]))
        links[owner] = {link.get("Id") for link in files[name]}
        places = [link.get("Target") for link in files.pop(name) if link.get("TargetMode") != "External"]
        if not {place[1:] if place.startswith("/") else normpath(join(dirname(owner), place)) for place in places} <= {*names}:
            found.add("something that is not in the file")
    kinds = {node.get("PartName") or node.get("Extension").lower() for node in files.pop("[Content_Types].xml")}
    if not all({"/" + name, name.rsplit(".", 1)[-1].lower()} & kinds for name in names if name != "[Content_Types].xml"):
        found.add("a part of unknown kind")
    return found | _rules([(root, links.get(name, set())) for name, root in files.items() if name.startswith("word/")])
