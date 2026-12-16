"""Private builds use a proved installed master without changing shared files."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO

from docx import Document
import pytest

from app import monthly_report_designs as designs, monthly_report_library as library
from app.monthly_report_model import (ReportDraft, ReportPeriod, ResolvedBlock,
                                      default_sections, synthetic_profiles)
from app.monthly_report_private_build import generate_reviewed, review_prepared, temporary_library
from app.monthly_report_private_master import freeze_master
from test_monthly_report_designs import master_reference
from test_monthly_report_master_install_compat import alternate, edit_package
from tests.conftest import requires_libreoffice


def _shared_files(root):
    return {str(path.relative_to(root)): sha256(path.read_bytes()).hexdigest()
            for path in root.rglob('*') if path.is_file()}


@pytest.fixture
def installed(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'shared'))
    original = master_reference(tmp_path)
    edit_package(original, lambda root, parts: alternate(root))
    pin = designs.install_master(original, actor='Synthetic reviewer', expected_revision=0)
    profile = designs.pin(synthetic_profiles()[0], latest_master=True)
    assert profile.template == designs.MASTER_PREFIX + pin
    return profile


def _draft(profile):
    section = next(section for section in default_sections() if section.key == 'activity')
    return ReportDraft(profile, ReportPeriod(2026, 9), 'Synthetic reviewer', (section,),
                       (ResolvedBlock('activity_summary', 'This month',
                                      text='Synthetic current inspection.'),), synthetic=True)


def test_private_master_stages_exact_recorded_bytes_and_leaves_shared_state(installed):
    profile = installed
    root = library._root()
    before = _shared_files(root)
    original = designs.source_for(profile).read_bytes()
    prepared = designs.render_source_for(profile).read_bytes()
    assert original != prepared
    frozen = freeze_master(profile)
    with temporary_library(prepare=frozen.stage):
        assert library._root() != root
        assert designs.source_for(profile).read_bytes() == original
        assert designs.render_source_for(profile).read_bytes() == prepared
        private_root = library._root()
    frozen.verify_current()
    assert not private_root.exists()
    assert _shared_files(root) == before


def test_private_master_refuses_missing_or_changed_preparation(installed):
    profile = installed
    frozen = freeze_master(profile)
    working = designs.render_source_for(profile)
    working.unlink()
    with pytest.raises(ValueError, match='working copy|unavailable'):
        freeze_master(profile)
    with pytest.raises(ValueError, match='unavailable|changed'):
        frozen.verify_current()


@requires_libreoffice
def test_private_master_build_uses_exact_review_and_creates_real_outputs(installed):
    profile = installed
    draft = _draft(profile)
    shared = library._root()
    before = _shared_files(shared)
    reviewed, checks = review_prepared(draft, ())
    assert reviewed != draft.fingerprint
    assert not [check for check in checks if check.blocking]
    with pytest.raises(ValueError, match='changed after review'):
        generate_reviewed(draft, (), expected_fingerprint='0' * 64)
    package = generate_reviewed(draft, (), expected_fingerprint=reviewed,
                                acknowledged_fingerprint=reviewed)
    assert package.pdf and package.pdf.startswith(b'%PDF-')
    document = Document(BytesIO(package.docx))
    assert any('Synthetic current inspection.' in paragraph.text for paragraph in document.paragraphs)
    after = _shared_files(shared)
    assert {path: after[path] for path in before} == before
    assert all(path.startswith('render-jobs/') and digest == sha256(b'').hexdigest()
               for path, digest in after.items() if path not in before)


def test_private_review_invalidates_if_master_metadata_changes(installed):
    draft = _draft(installed)
    reviewed, _ = review_prepared(draft, ())
    pin = designs.fingerprint(installed)
    metadata_path = library._root() / 'designs' / 'master' / 'metadata' / (pin + '.json')
    metadata = library._read(metadata_path)
    library._atomic_write(metadata_path, library._store_json_bytes({**metadata, 'synthetic_marker': 'changed'}))
    with pytest.raises(ValueError, match='changed after review'):
        generate_reviewed(draft, (), expected_fingerprint=reviewed,
                          acknowledged_fingerprint=reviewed)
