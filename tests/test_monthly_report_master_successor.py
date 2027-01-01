"""No company document in git: synthetic pinned-package invariants only."""
from dataclasses import replace
from hashlib import sha256
from zipfile import ZipFile

from docx import Document
from docx.oxml.ns import qn
from lxml import etree
import pytest
from tests.conftest import requires_libreoffice

from app import monthly_report_designs as designs, monthly_report_library as library
from app import monthly_report_master_successor as successor
from app.monthly_report_model import (ReportDraft, ReportPeriod, ResolvedBlock,
                                     default_sections, profile_sections, synthetic_profiles)
from app.monthly_report_section_inclusion import set_section_included


def _sha(path):
    return sha256(path.read_bytes()).hexdigest()


def _successor(reference, target, *, change_styles=False):
    with ZipFile(reference) as source, ZipFile(target, 'w') as out:
        for part in source.infolist():
            raw = source.read(part)
            if part.filename == 'word/document.xml':
                root = etree.fromstring(raw)
                body = root.find(qn('w:body'))
                proposals = next(p for p in body if 'Pending & Declined Proposals' in ''.join(p.itertext()))
                from copy import deepcopy
                ar = deepcopy(proposals)
                next(ar.iter(qn('w:t'))).text = 'Accounts Receivable'
                proposals.addprevious(ar)
                raw = etree.tostring(root)
            elif change_styles and part.filename == 'word/styles.xml':
                raw += b'\n'
            out.writestr(part, raw)
    return target


@pytest.fixture
def pair(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    baseline = tmp_path / 'baseline.docx'
    doc = Document()
    for section in default_sections():
        doc.add_heading(section.title, 1)
        doc.add_paragraph('Synthetic source sample.')
    doc.save(baseline)
    parent = designs.install_master(baseline, actor='Design QA', expected_revision=0)
    revision = _successor(baseline, tmp_path / 'ar.docx')
    monkeypatch.setattr(successor, 'PARENT', parent)
    monkeypatch.setattr(successor, 'SUCCESSOR', _sha(revision))
    return baseline, revision


def _fresh():
    profile = designs.pin(synthetic_profiles()[0])
    return ReportDraft(profile, ReportPeriod(2026, 9), 'Design QA', profile_sections(profile), ())


def test_ar_toggle_projects_only_for_render_and_rollback_does_not_repin(pair):
    baseline, revision = pair
    old = _fresh()
    saved = library.save_snapshot(old, expected_revision=0)
    assert successor.install_verified_successor(revision, actor='Design QA', expected_revision=1) == 2
    fresh = _fresh()
    assert fresh.profile.template != old.profile.template
    assert fresh.profile.section_order[9:12] == ('accounts_receivable', 'proposals', 'training')
    filled = replace(fresh, blocks=(ResolvedBlock('accounts_receivable_notes', 'This month', text='Synthetic invoice review.'),))
    omitted = set_section_included(filled, successor.AR, False)
    assert omitted.blocks == filled.blocks and omitted.profile.template == filled.profile.template
    projected = successor.project_for_render(omitted)
    assert projected == old
    assert successor.project_for_render(set_section_included(omitted, successor.AR, True)) == filled
    saved_new = library.save_snapshot(filled, expected_revision=1)
    with pytest.raises(library.RevisionConflict):
        designs.reactivate_ar_parent(1, actor='Design QA', expected_revision=1)
    assert designs.master_state()['default'] == _sha(revision)
    assert designs.reactivate_ar_parent(1, actor='Design QA', expected_revision=2) == 3
    assert _fresh().profile.template == old.profile.template
    assert library.load_snapshot_version(old.profile.contract, old.profile.key, old.period, 1) == saved
    assert library.load_snapshot(old.profile.contract, old.profile.key, old.period) == saved_new
    assert designs.pin(saved_new.draft.profile).template == fresh.profile.template
    assert designs.installed_master_download(2)['bytes'] == revision.read_bytes()
    assert designs.installed_master_download(3)['bytes'] == baseline.read_bytes()


def test_exact_package_changes_only_document_and_current_parent(pair, tmp_path, monkeypatch):
    baseline, revision = pair
    with pytest.raises(ValueError, match='not the verified'):
        successor.install_verified_successor(baseline, actor='Design QA', expected_revision=1)
    with pytest.raises(library.RevisionConflict):
        successor.install_verified_successor(revision, actor='Design QA', expected_revision=0)
    altered = _successor(baseline, tmp_path / 'ar-and-style.docx', change_styles=True)
    monkeypatch.setattr(successor, 'SUCCESSOR', _sha(altered))
    with pytest.raises(ValueError, match='outside its approved'):
        successor.install_verified_successor(altered, actor='Design QA', expected_revision=1)
    assert designs.master_state()['revision'] == 1


@requires_libreoffice
def test_ar_off_retains_parent_word_and_pdf_layout_while_on_shows_section(pair, tmp_path, monkeypatch):
    """A synthetic approved design is the only master changed by this test."""
    from app import pdf_converter
    from app.monthly_report_docx import _build_docx, canonical_docx
    import pymupdf as fitz

    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    _, revision = pair
    old = _fresh()
    before_word = _build_docx(old)
    successor.install_verified_successor(revision, actor='Synthetic reviewer', expected_revision=1)
    current = _fresh()
    disabled = set_section_included(current, successor.AR, False)
    disabled_word = _build_docx(disabled)
    enabled_word = _build_docx(current)
    # ZIP entry timestamps can vary between otherwise identical native builds.
    assert canonical_docx(disabled_word) == canonical_docx(before_word)

    snapshots = []
    for name, raw in (('parent', before_word), ('disabled', disabled_word), ('enabled', enabled_word)):
        source = tmp_path / f'{name}.docx'
        source.write_bytes(raw)
        pdf_path = pdf_converter.convert_to_pdf(source)
        try:
            with fitz.open(pdf_path) as pdf:
                pages = [(tuple(page.rect), page.get_text(), sha256(page.get_pixmap(alpha=False).samples).hexdigest())
                         for page in pdf]
            snapshots.append(pages)
        finally:
            pdf_path.unlink(missing_ok=True)
    assert snapshots[0] == snapshots[1]
    assert 'Accounts Receivable' not in '\n'.join(page[1] for page in snapshots[1])
    assert 'Accounts Receivable' in '\n'.join(page[1] for page in snapshots[2])


@requires_libreoffice
def test_reviewed_ar_statement_stays_in_its_section_in_actual_word_and_pdf(pair):
    from io import BytesIO
    from PIL import Image, ImageChops
    import pymupdf as fitz
    from app import monthly_report_sources as sources
    from app.monthly_report_asset_review import approve_all_assets
    from app.monthly_report_checks import preflight
    from app.monthly_report_content_policy import page_fingerprint
    from app.monthly_report_docx import generate_report
    from app.monthly_report_financial_policy import financial_output_gate
    from app.monthly_report_source_scope import correct_scope
    from tests.test_monthly_report_ar_pdf_upload_carryover import statement_bytes

    _, revision = pair
    successor.install_verified_successor(revision, actor='Synthetic reviewer', expected_revision=1)
    draft = _fresh()
    content, _ = sources.ingest(draft.profile, 'synthetic-statement.pdf', statement_bytes(1))
    scoped = correct_scope(content.source, draft.profile, (draft.profile.facilities[0].key,))
    source = replace(scoped, selected_pages=(1,),
                     client_page_reviews=((1, page_fingerprint(scoped, 1)),))
    content = replace(content, source=source)
    assert financial_output_gate(source=source, page=1, destination='accounts_receivable_pdf').allowed
    from app.monthly_report_price_cover import needs_cover
    # Elsewhere the statement's amounts would print covered (#1780).
    assert needs_cover(source, 1, 'water_reports') and not needs_cover(source, 1, 'accounts_receivable_pdf')
    block, = sources.prepare_pages(draft.profile, (content,), ((source.id, 'accounts_receivable_pdf'),))
    block = approve_all_assets(block)
    section = next(section for section in draft.sections if section.key == successor.AR)
    draft = replace(draft, sections=(section,), blocks=(block,), sources=(source,), synthetic=True)
    assert not [check for check in preflight(draft) if check.blocking]
    load = lambda ref: library.read_asset(draft.profile.contract, draft.profile.key, ref)
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=load)

    document = Document(BytesIO(package.docx))
    assert len(document.inline_shapes) == 1
    shape = document.inline_shapes[0]
    word_image = document.part.related_parts[shape._inline.graphic.graphicData.pic.blipFill.blip.embed].blob
    with Image.open(BytesIO(load(block.asset_hashes[0]))) as expected, Image.open(BytesIO(word_image)) as actual:
        assert actual.size == expected.size
        assert ImageChops.difference(actual.convert('RGB'), expected.convert('RGB')).getbbox() is None
        with fitz.open(stream=package.pdf, filetype='pdf') as pdf:
            # This no-cover synthetic master used to leave a blank first page
            # when its excluded organization heading was the only content
            # before a renderer-generated reflow separator.
            assert pdf[0].get_text().strip() or pdf[0].get_image_info(xrefs=True)
            # Resource dictionaries may be inherited by every page; count
            # only actually painted occurrences of the statement image.
            pages = [page for page in pdf if page.get_image_info(xrefs=True)]
            assert len(pages) == 1 and 'Accounts Receivable' in pages[0].get_text()
            assert '$1,234.56' not in '\n'.join(page.get_text() for page in pdf)
            image = pages[0].get_image_info(xrefs=True)
            assert len(image) == 1
            raw = pdf.extract_image(image[0]['xref'])['image']
            with Image.open(BytesIO(raw)) as printed:
                assert printed.size == expected.size
                assert ImageChops.difference(printed.convert('RGB'), expected.convert('RGB')).getbbox() is None
            left, top, right, bottom = image[0]['bbox']
            assert 0 <= left < right <= pages[0].rect.width
            assert 0 <= top < bottom <= pages[0].rect.height
            assert right - left > 400 and bottom - top > 580


def test_rollback_does_not_select_tampered_history(pair):
    _, revision = pair
    successor.install_verified_successor(revision, actor='Design QA', expected_revision=1)
    folder = library._root() / 'designs' / 'master'
    path = folder / 'history' / '00000001.json'
    history = library._read(path)
    library._atomic_write(path, library._store_json_bytes({**history, 'default': _sha(revision)}))
    with pytest.raises(ValueError, match='integrity'):
        designs.reactivate_ar_parent(1, actor='Design QA', expected_revision=2)
    assert designs.master_state()['revision'] == 2


def test_operator_commands_refuse_unmounted_store(pair, monkeypatch, capsys):
    from scripts import monthly_master_ar_rollout as cli
    monkeypatch.setattr(cli, '_mounted', lambda *args: False)
    with pytest.raises(ValueError, match='not on the configured persistent mount'):
        cli.main(['activate', '--expected-revision', '1', '--actor', 'Design QA'])
    monkeypatch.setattr(cli, '_mounted', lambda *args: True)
    cli.main(['status'])
    assert '"revision": 1' in capsys.readouterr().out
    monkeypatch.setattr(cli, 'build_successor', lambda *args: pair[1])
    cli.main(['prepare'])
    assert '"candidate_verified": true' in capsys.readouterr().out
    with pytest.raises(ValueError, match='exact current revision'):
        cli.main(['activate', '--expected-revision', '0', '--actor', 'Design QA'])
    cli.main(['activate', '--expected-revision', '1', '--actor', 'Design QA'])
    assert '"revision": 2' in capsys.readouterr().out
    cli.main(['restore', '--previous-revision', '1', '--expected-revision', '2', '--actor', 'Design QA'])
    assert '"revision": 3' in capsys.readouterr().out
