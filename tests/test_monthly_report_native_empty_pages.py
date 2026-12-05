"""Only positively cleared plain scorecard pages lose explicit page breaks."""
from io import BytesIO
from types import SimpleNamespace

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.section import WD_SECTION_START
from lxml import etree

from app.monthly_report_native_empty_pages import empty_scorecard_pages


def scenario(*, tail=False, section='scorecards'):
    doc=Document()
    doc.add_paragraph('RETAINED CURRENT TABLE CONTEXT')
    if tail: doc.add_page_break()
    old=doc.add_paragraph('Old source facts')._p
    closing=doc.add_paragraph()._p if tail else doc.add_page_break()._p
    if not tail: doc.add_paragraph('CURRENT TABLE CONTEXT')
    original=list(doc.element.body)
    plan=empty_scorecard_pages(original,{n:section for n in range(1,len(original)+1)})
    # Prove redaction, not just a currently blank paragraph.
    for t in old.iter(qn('w:t')):t.text=''
    pages=SimpleNamespace(live=set(),support=set(),headings=set())
    return doc,old,closing,plan,pages


@pytest.mark.parametrize('tail',[False,True])
def test_cleared_plain_page_break_is_removed_without_removing_roots(tail):
    doc,old,closing,plan,pages=scenario(tail=tail)
    # The retained first paragraph is not part of a cleared page in this case.
    if not tail:
        # Source page starts immediately after a Word boundary.
        first=doc.element.body[0];first.getparent().remove(first)
        # Recreate source proof before the final clear.
        next(old.iter(qn('w:t'))).text='Old source facts'
        plan=empty_scorecard_pages(list(doc.element.body),{n:'scorecards' for n in range(1,len(doc.element.body)+1)})
        next(old.iter(qn('w:t'))).text=''
    roots=tuple(doc.element.body)
    plan.apply(doc.element.body,pages,{old})
    assert not list(doc.element.iter(qn('w:br')))
    assert tuple(doc.element.body)==roots


@pytest.mark.parametrize('guard',['live','support','headings','not-cleared','current-text','unknown','new-insertion','other-section','authored-blank'])
def test_ambiguous_or_current_page_is_preserved(guard):
    doc=Document();old=doc.add_paragraph('Old facts')._p;end=doc.add_page_break()._p;doc.add_paragraph('Current table')
    if guard=='unknown':old.append(OxmlElement('w:bookmarkStart'))
    if guard=='authored-blank':next(old.iter(qn('w:t'))).text=''
    plan=empty_scorecard_pages(list(doc.element.body),{n:('activity' if guard=='other-section' else 'scorecards') for n in range(1,len(doc.element.body)+1)})
    next(old.iter(qn('w:t'))).text='Current' if guard=='current-text' else ''
    pages=SimpleNamespace(live=set(),support=set(),headings=set())
    if guard in ('live','support','headings'):getattr(pages,guard).add(old)
    if guard=='new-insertion':old.addnext(OxmlElement('w:p'))
    before=len(list(doc.element.iter(qn('w:br'))))
    plan.apply(doc.element.body,pages,set() if guard=='not-cleared' else {old})
    assert len(list(doc.element.iter(qn('w:br'))))==before


def test_word_section_boundary_and_its_header_reference_are_untouched():
    doc=Document();old=doc.add_paragraph('Old facts')._p;doc.add_page_break();doc.add_section(WD_SECTION_START.NEW_PAGE);doc.add_paragraph('Current table')
    roots=list(doc.element.body);plan=empty_scorecard_pages(roots,{n:'scorecards' for n in range(1,len(roots)+1)})
    boundaries=[n for n in doc.element.iter(qn('w:sectPr'))];before=[n.xml for n in boundaries]
    next(old.iter(qn('w:t'))).text=''
    plan.apply(doc.element.body,SimpleNamespace(live=set(),support=set(),headings=set()),{old})
    assert [n.xml for n in doc.element.iter(qn('w:sectPr'))]==before


def test_exact_native_table_survives_while_cleared_shared_pages_reflow(tmp_path):
    from app.monthly_report_import import inspect_docx, imported_draft
    from app.monthly_report_sections import build_section_import
    from app.monthly_report_model import ReportProfile,ReportPeriod,Facility
    from app.monthly_report_native_layout import build_native_docx
    doc=Document();doc.add_paragraph('Synthetic Campus');doc.add_section(WD_SECTION_START.NEW_PAGE);doc.add_heading('MONTHLY SCORECARDS',1);doc.add_section(WD_SECTION_START.NEW_PAGE)
    doc.add_paragraph('Old monthly prose');doc.add_page_break();doc.add_paragraph('Thermal Services Requirements and Capacity')
    table=doc.add_table(rows=2,cols=2)
    for cell,text in zip((c for r in table.rows for c in r.cells),('Campus','Capacity','Synthetic Campus','123')):cell.text=text
    doc.add_page_break();doc.add_paragraph('Old trailing prose')
    source=tmp_path/'source.docx';doc.save(source);i=inspect_docx(source)
    item=next(x for x in i.items if x.kind=='table')
    profile=ReportProfile('Synthetic contract','synthetic','Synthetic Campus',(Facility('synthetic','Synthetic Campus'),))
    plan={'key':'scorecards','target':'scorecards','approved':True,'selected':[item.id],'destinations':{item.id:'thermal_capacity'}}
    mapped,_=build_section_import(source,i,(plan,),profile=profile,period=ReportPeriod(2026,11))
    draft=imported_draft(profile,ReportPeriod(2026,11),'Synthetic operator',mapped)
    for section in (None,'scorecards'):
        for master in (False,True):
            raw=build_native_docx(draft,source,section_key=section,master=master)
            result=Document(BytesIO(raw))
            # Preview slicing replaces its terminal Word boundary, so that
            # tail stays conservative. Full-document roots retain exact proof.
            assert len(list(result.element.iter(qn('w:br')))) == (2 if section else 1)
            assert [[c.text for c in r.cells] for r in result.tables[0].rows]==[['Campus','Capacity'],['Synthetic Campus','123']]
            assert 'Old monthly' not in '\n'.join(p.text for p in result.paragraphs)


def test_authored_page_break_without_cleared_source_text_is_not_cleanup_consent():
    doc=Document();blank=doc.add_paragraph()._p;doc.add_page_break();doc.add_paragraph('Current table')
    plan=empty_scorecard_pages(list(doc.element.body),{n:'scorecards' for n in range(1,len(doc.element.body)+1)})
    plan.apply(doc.element.body,SimpleNamespace(live=set(),support=set(),headings=set()),{blank})
    assert len(list(doc.element.iter(qn('w:br'))))==1


@pytest.mark.parametrize('guard',['live','support','headings','text','unknown'])
def test_changed_tail_delimiter_remains_untouched(guard):
    doc,old,closing,plan,pages=scenario(tail=True)
    delimiter=old.getprevious()
    if guard in ('live','support','headings'):getattr(pages,guard).add(delimiter)
    elif guard=='unknown':delimiter.append(OxmlElement('w:bookmarkStart'))
    else:
        run=OxmlElement('w:r');text=OxmlElement('w:t');text.text='Current note';run.append(text);delimiter.append(run)
    plan.apply(doc.element.body,pages,{old})
    assert len(list(doc.element.iter(qn('w:br'))))==1


@pytest.mark.parametrize('where',['before','after'])
def test_tail_new_neighbor_is_not_erased_by_stale_page_proof(where):
    doc,old,closing,plan,pages=scenario(tail=True)
    new=OxmlElement('w:p')
    if where=='before':old.addprevious(new)
    else:closing.addnext(new)
    plan.apply(doc.element.body,pages,{old})
    assert len(list(doc.element.iter(qn('w:br'))))==1


def test_cleared_text_after_current_table_does_not_prove_a_whole_empty_page():
    doc=Document();doc.add_table(rows=1,cols=1).cell(0,0).text='Current'
    old=doc.add_paragraph('Old prose after current table')._p;doc.add_page_break();doc.add_paragraph('Next page')
    plan=empty_scorecard_pages(list(doc.element.body),{n:'scorecards' for n in range(1,len(doc.element.body)+1)})
    next(old.iter(qn('w:t'))).text=''
    plan.apply(doc.element.body,SimpleNamespace(live=set(),support=set(),headings=set()),{old})
    assert len(list(doc.element.iter(qn('w:br'))))==1


def test_new_extra_tail_break_is_not_covered_by_single_break_proof():
    doc,old,closing,plan,pages=scenario(tail=True)
    delimiter=old.getprevious();run=OxmlElement('w:r');br=OxmlElement('w:br');br.set(qn('w:type'),'page');run.append(br);delimiter.append(run)
    plan.apply(doc.element.body,pages,{old})
    assert len(list(doc.element.iter(qn('w:br'))))==2


def test_logical_section_change_is_not_an_empty_physical_page_ending():
    doc=Document();doc.add_table(rows=1,cols=1).cell(0,0).text='Current thermal table';delimiter=doc.add_page_break()._p
    old=doc.add_paragraph('Old utility prose')._p;heading=doc.add_heading('MBCX REPORTS',1)._p
    roots=list(doc.element.body);sections={n:('scorecards' if n<=3 else 'mbcx') for n in range(1,len(roots)+1)}
    plan=empty_scorecard_pages(roots,sections);next(old.iter(qn('w:t'))).text=''
    pages=SimpleNamespace(live={heading},support=set(),headings={heading})
    plan.apply(doc.element.body,pages,{old})
    assert len(list(delimiter.iter(qn('w:br'))))==1


@pytest.mark.parametrize('guard',['continuous','boundary-text','boundary-bookmark','boundary-live'])
def test_boundary_with_current_payload_or_continuous_flow_does_not_end_page(guard):
    doc=Document();doc.add_table(rows=1,cols=1);doc.add_page_break();old=doc.add_paragraph('Old source prose')._p
    doc.add_section(WD_SECTION_START.CONTINUOUS if guard=='continuous' else WD_SECTION_START.NEW_PAGE)
    boundary=old.getnext()
    if guard=='boundary-text':
        run=OxmlElement('w:r');text=OxmlElement('w:t');text.text='Current boundary note';run.append(text);boundary.append(run)
    if guard=='boundary-bookmark':boundary.append(OxmlElement('w:bookmarkStart'))
    roots=list(doc.element.body);plan=empty_scorecard_pages(roots,{n:'scorecards' for n in range(1,len(roots)+1)})
    next(old.iter(qn('w:t'))).text=''
    pages=SimpleNamespace(live={boundary} if guard=='boundary-live' else set(),support=set(),headings=set())
    plan.apply(doc.element.body,pages,{old})
    assert len(list(doc.element.iter(qn('w:br'))))==1


def test_logical_section_start_does_not_prove_page_is_empty():
    doc=Document();current=doc.add_paragraph('Current previous section')._p;old=doc.add_paragraph('Old scorecard prose')._p;delimiter=doc.add_page_break()._p;doc.add_paragraph('Current table context')
    roots=list(doc.element.body);sections={n:('activity' if n==1 else 'scorecards') for n in range(1,len(roots)+1)}
    plan=empty_scorecard_pages(roots,sections);next(old.iter(qn('w:t'))).text=''
    plan.apply(doc.element.body,SimpleNamespace(live={current},support=set(),headings=set()),{old})
    assert len(list(delimiter.iter(qn('w:br'))))==1


def _bookmark_pair(paragraph, identity='9', name='ScorecardMark'):
    start = OxmlElement('w:bookmarkStart')
    start.set(qn('w:id'), identity)
    start.set(qn('w:name'), name)
    end = OxmlElement('w:bookmarkEnd')
    end.set(qn('w:id'), identity)
    paragraph.append(start)
    return start, end


def _guarded_doc(mutate):
    doc = Document()
    old = doc.add_paragraph('Old facts')._p
    doc.add_page_break()
    current = doc.add_paragraph('Current table')._p
    mutate(old, current)
    plan = empty_scorecard_pages(
        list(doc.element.body),
        {n: 'scorecards' for n in range(1, len(doc.element.body) + 1)})
    for t in old.iter(qn('w:t')):
        t.text = ''
    plan.apply(doc.element.body,
               SimpleNamespace(live=set(), support=set(), headings=set()), {old})
    return doc


def test_paired_bookmark_in_cleared_paragraph_preserves_break():
    def mutate(old, current):
        start, end = _bookmark_pair(old)
        old.append(end)
    doc = _guarded_doc(mutate)
    assert len(list(doc.element.iter(qn('w:br')))) == 1


def test_bookmark_spanning_cleared_and_retained_paragraphs_preserves_break():
    def mutate(old, current):
        start, end = _bookmark_pair(old)
        current.append(end)
    doc = _guarded_doc(mutate)
    assert len(list(doc.element.iter(qn('w:br')))) == 1


def test_bookmark_in_delimiter_paragraph_preserves_break():
    def mutate(old, current):
        delimiter = old.getnext()
        start, end = _bookmark_pair(delimiter)
        delimiter.append(end)
    doc = _guarded_doc(mutate)
    assert len(list(doc.element.iter(qn('w:br')))) == 1


@pytest.mark.parametrize('tag', ['fldSimple', 'hyperlink', 'sdt', 'commentReference'])
def test_field_and_link_markup_in_cleared_paragraph_preserves_break(tag):
    def mutate(old, current):
        node = OxmlElement('w:' + tag)
        if tag == 'fldSimple':
            node.set(qn('w:instr'), ' PAGE ')
        old.append(node)
    doc = _guarded_doc(mutate)
    assert len(list(doc.element.iter(qn('w:br')))) == 1


def test_postproof_bookmark_insertion_preserves_break():
    doc, old, closing, plan, pages = scenario()
    start, end = _bookmark_pair(old)
    old.append(end)
    plan.apply(doc.element.body, pages, {old})
    assert len(list(doc.element.iter(qn('w:br')))) == 1


def test_unrelated_bookmark_survives_cleared_page_cleanup():
    doc = Document()
    retained = doc.add_paragraph('Current table context')._p
    start, end = _bookmark_pair(retained, identity='11', name='RetainedMark')
    retained.append(end)
    doc.add_page_break()
    old = doc.add_paragraph('Old facts')._p
    closing = doc.add_paragraph()._p
    plan = empty_scorecard_pages(
        list(doc.element.body),
        {n: 'scorecards' for n in range(1, len(doc.element.body) + 1)})
    for t in old.iter(qn('w:t')):
        t.text = ''
    bookmark_xml = etree.tostring(start)
    plan.apply(doc.element.body,
               SimpleNamespace(live=set(), support=set(), headings=set()), {old})
    assert not list(doc.element.iter(qn('w:br')))
    assert etree.tostring(start) == bookmark_xml
