"""No company document in git: synthetic pinned-package invariants only."""
from dataclasses import replace
from hashlib import sha256
from zipfile import ZipFile

from docx import Document
from docx.oxml.ns import qn
from lxml import etree
import pytest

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
