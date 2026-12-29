"""Report files keep the rules Word insists on, and the check on them finds a broken one (#304). Synthetic data only."""
from copy import deepcopy
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from PIL import Image
import pytest

from app.monthly_report_word_order import arrange, design_marks, settle
import word_file_rules

PARAGRAPH_ID = "{http://schemas.microsoft.com/office/word/2010/wordml}paraId"


def saved(document):
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def picture(paragraph):
    data = BytesIO()
    Image.new("RGB", (40, 30), (10, 120, 60)).save(data, "PNG")
    data.seek(0)
    return paragraph.add_run().add_picture(data)._inline.docPr


@pytest.fixture
def document():
    """A sound file with everything that the rules look at."""
    document = Document()
    document.settings.element.find(qn("w:zoom")).set(qn("w:percent"), "100")
    paragraph = document.add_paragraph("Synthetic words")
    paragraph._p.set(PARAGRAPH_ID, "10000001")
    for name in ("pageBreakBefore", "spacing", "ind", "jc"):
        getattr(paragraph._p.get_or_add_pPr(), "get_or_add_" + name)()
    paragraph.alignment = 1
    paragraph._p.append(parse_xml(f'<w:bookmarkStart {nsdecls("w")} w:id="1" w:name="synthetic"/>'))
    paragraph._p.append(parse_xml(f'<w:bookmarkEnd {nsdecls("w")} w:id="1"/>'))
    document.add_table(2, 2)
    picture(document.add_paragraph())
    document.sections[0].header.paragraphs[0].text = "Synthetic header"
    assert word_file_rules.of_file(saved(document)) == set()
    return document


@pytest.mark.parametrize("kind, names", [
    ("w:pPr", "pStyle keepNext keepLines pageBreakBefore widowControl numPr tabs spacing ind jc sectPr"),
    ("w:tblPr", "tblStyle bidiVisual jc tblLayout"),
    ("w:tcPr", "tcW gridSpan vMerge vAlign"),
    ("w:sectPr", "type pgSz pgMar titlePg"),
])
def test_added_settings_end_in_words_order(kind, names):
    """python-docx puts each setting that it knows in its place. Here each was added at the front."""
    expected, added = OxmlElement(kind), OxmlElement(kind)
    for name in names.split():
        getattr(expected, "get_or_add_" + name)()
        added.insert(0, OxmlElement("w:" + name))
    arrange(added)
    assert [node.tag for node in added] == [node.tag for node in expected]


def test_a_setting_word_does_not_list_stays_behind_its_neighbour():
    settings = parse_xml(f'<w:pPr {nsdecls("w")}><w:jc w:val="left"/><w:synthetic/><w:keepNext/></w:pPr>')
    arrange(settings)
    assert [node.tag for node in settings] == [qn("w:keepNext"), qn("w:jc"), qn("w:synthetic")]


def test_settings_added_behind_the_content_move_before_it(document):
    paragraph, row = document.paragraphs[0]._p, document.tables[0].rows[0]._tr
    owners = {"w:pPr": paragraph, "w:rPr": paragraph.r_lst[0], "w:tcPr": row.tc_lst[0], "w:trPr": row}
    row.insert(0, OxmlElement("w:tblPrEx"))  # A row's exceptions to its table stand before its settings.
    for kind, owner in owners.items():
        settings = owner.find(qn(kind))
        owner.append(OxmlElement(kind) if settings is None else settings)
    assert "settings that do not come first" in word_file_rules.of_file(saved(document))
    settle(document)
    assert word_file_rules.of_file(saved(document)) == set()
    assert [node.tag for node in row] == [qn("w:tblPrEx"), qn("w:trPr"), qn("w:tc"), qn("w:tc")]


def test_a_design_keeps_its_own_order_where_the_report_changes_nothing(document):
    own = f'<w:pPr {nsdecls("w")}><w:ind w:left="20"/><w:spacing w:after="0"/></w:pPr>'
    left, changed = document.add_paragraph("Left alone")._p, document.add_paragraph("Changed")._p
    for paragraph in (left, changed):
        paragraph.insert(0, parse_xml(own))
    left.r_lst[0].append(OxmlElement("w:rPr"))
    marks = design_marks(document)
    changed.pPr.append(OxmlElement("w:keepNext"))
    changed.r_lst[0].append(OxmlElement("w:rPr"))
    settle(document, marks)
    assert [node.tag for node in left.pPr] == [qn("w:ind"), qn("w:spacing")]
    assert [node.tag for node in changed.pPr] == [qn("w:keepNext"), qn("w:spacing"), qn("w:ind")]
    assert [node.tag for node in left.r_lst[0]] == [qn("w:t"), qn("w:rPr")]
    assert [node.tag for node in changed.r_lst[0]] == [qn("w:rPr"), qn("w:t")]


def test_copies_get_numbers_of_their_own(document):
    words = document.add_paragraph("Numbered in the design")
    words._p.set(PARAGRAPH_ID, "10000002")
    drawn = picture(words)
    number = drawn.get("id")
    marks = design_marks(document)
    words._p.addprevious(deepcopy(words._p))
    picture(document.sections[0].header.paragraphs[0])  # python-docx starts again at 1 in each part.
    assert word_file_rules.of_file(saved(document)) == {"a paragraph used twice", "a picture number used twice"}
    settle(document, marks)
    assert word_file_rules.of_file(saved(document)) == set()
    assert drawn.get("id") == number and words._p.get(PARAGRAPH_ID) == "10000002"


def body(document, xml):
    document.element.body.insert(0, parse_xml(xml.replace(">", f" {nsdecls('w', 'r')}>", 1)))


@pytest.mark.parametrize("rule, harm", [
    ("settings out of order", lambda d: d.paragraphs[0]._p.pPr.append(OxmlElement("w:keepNext"))),
    ("settings that do not come first", lambda d: d.paragraphs[0]._p.insert(0, OxmlElement("w:r"))),
    ("a setting without its value", lambda d: d.tables[0].cell(0, 0)._tc.tcPr.append(OxmlElement("w:shd"))),
    ("a table cell that does not end with a paragraph",
     lambda d: d.tables[0].cell(0, 0)._tc.append(deepcopy(d.tables[0]._tbl))),
    ("a table row without cells", lambda d: d.tables[0]._tbl.append(OxmlElement("w:tr"))),
    ("a table without rows or column widths", lambda d: d.tables[0]._tbl.remove(d.tables[0]._tbl.tblGrid)),
    ("a paragraph or table in the wrong place", lambda d: d.paragraphs[0]._p.append(OxmlElement("w:p"))),
    ("two headers or footers of one kind",
     lambda d: d.element.body.sectPr.insert(0, deepcopy(d.element.body.sectPr[0]))),
    ("page settings inside a cell, text box, header or footer",
     lambda d: d.tables[0].cell(0, 0).paragraphs[0]._p.get_or_add_pPr().append(OxmlElement("w:sectPr"))),
    ("a paragraph used twice", lambda d: d.element.body.insert(0, parse_xml(
        f'<w:p {nsdecls("w")} xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" w14:paraId="10000001"/>'))),
    ("a bookmark used twice", lambda d: body(
        d, '<w:p><w:bookmarkStart w:id="1" w:name="second"/><w:bookmarkEnd w:id="1"/></w:p>')),
    ("a bookmark name used twice", lambda d: body(
        d, '<w:p><w:bookmarkStart w:id="2" w:name="synthetic"/><w:bookmarkEnd w:id="2"/></w:p>')),
    ("a bookmark without both ends", lambda d: body(d, '<w:p><w:bookmarkStart w:id="2" w:name="second"/></w:p>')),
    ("a field that is not closed", lambda d: body(d, '<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r></w:p>')),
    ("something that is not in the file", lambda d: body(d, '<w:p><w:hyperlink r:id="rId99"/></w:p>')),
    ("a picture number used twice", lambda d: [picture(d.add_paragraph()).set("id", "7") for _ in range(2)]),
])
def test_the_check_finds_what_word_refuses(document, rule, harm):
    harm(document)
    assert word_file_rules.of_file(saved(document)) == {rule}
    assert word_file_rules.of_design(document) == {rule}


@pytest.mark.parametrize("rule, change", [
    ("two parts of one name", lambda parts: parts.update({"WORD/document.xml": parts["word/document.xml"]})),
    ("something that is not in the file", lambda parts: parts.pop("word/styles.xml")),
    ("a part of unknown kind", lambda parts: parts.update({"word/media/synthetic.unknown": b""})),
])
def test_the_check_finds_a_damaged_package(document, rule, change):
    with ZipFile(BytesIO(saved(document))) as package:
        parts = {name: package.read(name) for name in package.namelist()}
    change(parts)
    output = BytesIO()
    with ZipFile(output, "w") as package:
        for name, data in parts.items():
            package.writestr(name, data)
    assert word_file_rules.of_file(output.getvalue()) == {rule}
