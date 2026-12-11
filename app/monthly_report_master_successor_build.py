"""Reproduce the verified AR successor without shipping any master bytes."""
from copy import deepcopy
from pathlib import Path
import re
from zipfile import ZIP_STORED, ZipFile

from docx.oxml.ns import qn
from lxml import etree as E

from app.monthly_report_divider_numerals import MC
from app.monthly_report_import import _text
from app.monthly_report_master_successor import PARENT, SUCCESSOR, PART, _digest
from app.monthly_report_native_section_inclusion import _replace_span


def build_successor(source: Path, out: Path):
    if _digest(source) != PARENT:
        raise ValueError('The installed master does not match the verified AR parent.')
    def ns(name):
        return E.QName(name).localname

    part = PART
    with ZipFile(source) as a:
        xml = E.fromstring(a.read(part))
        body = xml.find(qn('w:body'))
        original = list(body)
        used = {value for node in xml.iter() for key, value in node.attrib.items()
                if ns(key).lower().endswith('id')}
        serial = 0

        def unique():
            nonlocal serial
            serial += 1
            return serial

        def fresh(node):
            cp = deepcopy(node)
            for x in cp.iter():
                for k, v in list(x.attrib.items()):
                    name = ns(k)
                    if name in ('paraId', 'anchorId', 'editId'):
                        new = f'{0x4A000000 + unique():08X}'
                    elif name == 'id' and ns(x.tag) in ('docPr', 'cNvPr'):
                        new = str(1010000000 + unique())
                    elif name in ('id', 'spid') and ns(x.tag) in ('shape', 'group'):
                        new = f'_x0000_s{9000 + unique()}' if v.startswith('_x0000_') else f'AR artwork {unique()}'
                    else:
                        continue
                    assert new not in used
                    used.add(new)
                    x.set(k, new)
            return cp

        def leaf(node):
            return [p for p in node.iter(qn('w:p')) if not any(True for _ in p.iterdescendants(qn('w:p')))]

        def para(p):
            return ''.join((t.text or '' for t in p.iter(qn('w:t'))))

        def change(node, old, new, n):
            ps = [p for p in leaf(node) if para(p) == old]
            assert len(ps) == n, (old, len(ps))
            for p in ps:
                _replace_span(p, 0, len(old), new)

        def renumber(node, old, new, n):
            ps = [p for p in leaf(node) if para(p) == old]
            assert len(ps) == n, (old, len(ps))
            for p in ps:
                start = old.index('10') if '10' in old else old.index('11')
                _replace_span(p, start, start + 2, new)

        # Body offsets apply only to the hash-verified parent above. Preserve
        # both display alternatives of the native contents and divider art.
        toc = original[2]
        p10 = 'Section 10: Pending & Declined Proposals'
        p11 = 'Section 11: Training Summary'
        ps = [p for p in leaf(toc) if para(p) == p10]
        assert len(ps) == 2
        for p in ps:
            cp = fresh(p)
            _replace_span(cp, len('Section 10: '), len(p10), 'Accounts Receivable')
            p.addprevious(cp)
        renumber(toc, p10, '11', 2)
        renumber(toc, p11, '12', 2)
        art, spacer, title = map(fresh, original[280:283])
        assert 'PENDING & DECLINED PROPOSALS' in _text(title)
        change(title, 'PENDING & DECLINED PROPOSALS', 'ACCOUNTS RECEIVABLE', 2)

        def number_branch(node, num):
            alts = [a for a in node.iter(MC + 'AlternateContent') if [para(b) for b in a] == [num, num]]
            assert len(alts) == 1
            return alts[0]

        # Use the proven width of the native two-digit 11 box. Less width
        # clips its second digit in the final PDF without changing Word text.
        p10_branch = number_branch(original[282], '10')
        training_11 = number_branch(original[344], '11')
        for child in ('wp:extent', 'a:ext'):
            pnode = next(p10_branch.iter(qn(child)))
            tnode = next(training_11.iter(qn(child)))
            pnode.set('cx', tnode.get('cx'))
        vml = '{urn:schemas-microsoft-com:vml}shape'
        shape = next(p10_branch.iter(vml))
        training_shape = next(training_11.iter(vml))
        target_width = re.search('width:([.0-9]+)pt', training_shape.get('style')).group(1)
        shape.set('style', re.sub('width:[.0-9]+pt', 'width:' + target_width + 'pt', shape.get('style'), count=1))
        change(p10_branch, '10', '11', 2)
        change(original[344], '11', '12', 2)
        finish = fresh(original[327])
        assert finish.find('.//' + qn('w:sectPr')) is not None and (not _text(finish))
        # Do not carry the Proposals body's running chrome into its divider.
        section_end = finish.find('.//' + qn('w:sectPr'))
        for child in list(section_end):
            if child.tag in (qn('w:headerReference'), qn('w:footerReference')):
                section_end.remove(child)
        plain = fresh(original[284])
        assert not _text(plain) and plain.find('.//' + qn('w:sectPr')) is None
        for x in (art, spacer, title, plain, finish):
            original[280].addprevious(x)
        raw = E.tostring(xml, encoding='UTF-8', xml_declaration=True, standalone=True)
        # Store without compression for a stable digest across zlib versions.
        with ZipFile(out, 'w') as b:
            for inf in a.infolist():
                b.writestr(inf, raw if inf.filename == part else a.read(inf), compress_type=ZIP_STORED)
    if _digest(out) != SUCCESSOR:
        raise ValueError('The generated package does not match the verified AR successor.')
    return out
