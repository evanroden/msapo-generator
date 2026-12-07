"""Large authentic-fixture admission above the former 32 MiB cap (#219).

Synthetic bytes only. These tests pin the admission mechanism Evan's AUTH
runs rely on: a native DOCX above 32 MiB is admitted through the shared
library and staged through run-copy admission with the same hash
verification and atomic refusal as smaller fixtures. AUTH01/02/03
themselves remain Evan's private runs.
"""
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from docx import Document
import pytest

from app import memory
from app import monthly_report_fixture_admission as admission
from app import monthly_report_fixture_runs as runs
from app import monthly_report_fixture_vault as vault
from app import monthly_report_testing as testing
from app.monthly_report_model import Facility, ReportProfile
from app.monthly_report_shared_fixtures import MAX_FIXTURE_BYTES, SharedFixtureLibrary
from app.monthly_report_start import report_key

MIB = 1024 * 1024


def metadata(contract="Synthetic large contract", site="synthetic-large-site"):
    return vault.FixtureMetadata(
        friendly_name="Synthetic large previous report",
        source=vault.ReportIdentity(contract, (site,), "2026-09"),
        target=vault.ReportIdentity(contract, (site,), "2026-10"),
        scenario="AUTH01",
        owner_expectations="Carry reusable contacts; keep prior monthly work historical.",
        expected_content=(vault.ExpectedSection("Activity", includes=("Synthetic inspection",)),),
        confirmed_at="2026-12-05T12:00:00+00:00",
    )


def small_docx():
    result = BytesIO()
    with ZipFile(result, "w") as package:
        package.writestr("[Content_Types].xml",
                         '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        package.writestr("word/document.xml",
                         '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                         '<w:body><w:p><w:r><w:t>SYNTHETIC LARGE REPORT ONLY</w:t></w:r></w:p></w:body></w:document>')
    return result.getvalue()


def stored_docx(media_bytes):
    """Minimal native DOCX whose stored media member sets the file size."""
    payload = BytesIO()
    with ZipFile(payload, "w", compression=ZIP_STORED) as package:
        with ZipFile(BytesIO(small_docx())) as source:
            for member in source.infolist():
                package.writestr(member.filename, source.read(member.filename))
        package.writestr("word/media/synthetic-photo.jpg", b"\x7f" * media_bytes)
    return payload.getvalue()


def exact_size_docx(total_bytes):
    """Stored DOCX of exactly ``total_bytes`` (stored sizes move 1:1)."""
    probe = stored_docx(0)
    return stored_docx(total_bytes - len(probe))


def profile():
    sites = (Facility("synthetic-large-site", "Synthetic Large Site"),)
    return ReportProfile("Synthetic large contract", report_key(sites), "Synthetic Report", sites)


@contextmanager
def run(token):
    with testing.isolated(token * 32):
        root = memory._data_dir()
        yield runs.FixtureRunContext(testing.scope(), testing.generation(), root)


@pytest.fixture
def ample_disk(monkeypatch):
    monkeypatch.setattr(admission.os, "fstatvfs",
                        lambda _: SimpleNamespace(f_bavail=2 ** 34, f_frsize=1))


def test_default_fixture_bound_matches_raised_docx_intake():
    assert MAX_FIXTURE_BYTES == 256 * MIB
    assert MAX_FIXTURE_BYTES > 32 * MIB


def test_shared_library_admits_fixture_above_32_mib_with_verified_hash(tmp_path):
    native_docx = stored_docx(33 * MIB)
    assert len(native_docx) > 32 * MIB
    library = SharedFixtureLibrary(tmp_path)
    receipt = library.upload(native_docx, metadata())
    assert receipt.original_size == len(native_docx)
    assert receipt.original_sha256 == sha256(native_docx).hexdigest()
    reopened = SharedFixtureLibrary(tmp_path)
    assert reopened.list().fixtures == (receipt,)
    assert reopened.download(receipt.fixture_id) == native_docx
    replay = library.replay_copy(receipt.fixture_id, run_id="1" * 32, generation="2" * 32)
    assert replay.original_path.read_bytes() == native_docx


def test_large_fixture_stages_through_admission_and_inspects(tmp_path, monkeypatch, ample_disk):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    doc = Document()
    doc.add_heading("Synthetic Large Site", 0)
    doc.add_paragraph("September 2026 Monthly Report")
    doc.add_heading("1 Monthly Activity Summary", 1)
    doc.add_paragraph("Synthetic inspection completed; synthetic follow-up remains open.")
    base = BytesIO()
    doc.save(base)
    payload = BytesIO()
    with ZipFile(payload, "w", compression=ZIP_STORED) as package:
        with ZipFile(BytesIO(base.getvalue())) as source:
            for member in source.infolist():
                package.writestr(member.filename, source.read(member.filename))
        package.writestr("word/media/synthetic-photo.jpg", b"\x7f" * (33 * MIB))
    native_docx = payload.getvalue()
    assert len(native_docx) > 32 * MIB
    library = SharedFixtureLibrary(tmp_path)
    receipt = library.upload(native_docx, metadata())
    with run("b"):
        staged = runs.stage_fixture(library, receipt.fixture_id, "b" * 32, profile())
        assert staged.inspection.sha256 == receipt.original_sha256
        assert staged.source_path.read_bytes() == native_docx
        record = runs.read_run_fixture(library, "b" * 32)
        assert record is not None
        assert record.lineage.original_sha256 == receipt.original_sha256
        resumed = runs.resume_fixture(record, profile())
        assert resumed.inspection.sha256 == receipt.original_sha256


def test_truncated_large_fixture_refused_without_mutating_library(tmp_path):
    library = SharedFixtureLibrary(tmp_path)
    kept = library.upload(small_docx(), metadata())
    truncated = stored_docx(33 * MIB)[:-100]
    with pytest.raises(ValueError, match="native Starting report DOCX"):
        library.upload(truncated, metadata())
    assert library.list().fixtures == (kept,)
    bucket = tmp_path / "_enfra_shared_fixtures_v1"
    assert not [name for name in bucket.iterdir() if name.name.startswith(".pending-")]


def test_expanded_budget_breach_refused_without_mutating_library(tmp_path):
    """A compressible member expanding past the native budget never admits."""
    library = SharedFixtureLibrary(tmp_path)
    kept = library.upload(small_docx(), metadata())
    payload = BytesIO()
    with ZipFile(payload, "w", compression=ZIP_DEFLATED) as package:
        with ZipFile(BytesIO(small_docx())) as source:
            for member in source.infolist():
                package.writestr(member.filename, source.read(member.filename))
        info = ZipInfo("word/media/synthetic-photo.jpg")
        info.compress_type = ZIP_DEFLATED
        with package.open(info, "w") as member:
            remaining = 129 * MIB  # past the 128 MiB single-member budget
            while remaining:
                chunk = b"\x00" * min(MIB, remaining)
                member.write(chunk)
                remaining -= len(chunk)
    oversized = payload.getvalue()
    assert len(oversized) < MIB  # compressible: refusal is the budget, not size
    with pytest.raises(ValueError, match="budget"):
        library.upload(oversized, metadata())
    assert library.list().fixtures == (kept,)


def test_fixture_bound_boundary_at_configured_limit(tmp_path):
    library = SharedFixtureLibrary(tmp_path, max_fixture_bytes=MIB,
                                   max_library_bytes=4 * MIB, max_run_copy_bytes=4 * MIB)
    at_bound = exact_size_docx(MIB)
    assert len(at_bound) == MIB
    receipt = library.upload(at_bound, metadata())
    assert receipt.original_size == MIB
    over_bound = exact_size_docx(MIB + 1)
    assert len(over_bound) == MIB + 1
    with pytest.raises(vault.VaultQuotaExceeded, match="upload limit"):
        library.upload(over_bound, metadata())
    assert library.list().fixtures == (receipt,)


def test_install_receipt_accepts_max_fixture_and_refuses_above():
    digest = "a" * 64
    receipt = {
        "source.docx": {"size": MAX_FIXTURE_BYTES, "sha256": digest},
        "lineage.json": {"size": 1024, "sha256": digest},
        vault._TRANSACTION: {"size": 256, "sha256": digest},
    }
    reservation = admission.CopyReservation("a" * 32, "b" * 32, MAX_FIXTURE_BYTES + 1280)
    admission._validate_receipt(receipt, reservation)
    receipt["source.docx"] = {"size": MAX_FIXTURE_BYTES + 1, "sha256": digest}
    over = admission.CopyReservation("a" * 32, "b" * 32, MAX_FIXTURE_BYTES + 1281)
    with pytest.raises(ValueError, match="receipt"):
        admission._validate_receipt(receipt, over)


def test_active_copy_budget_admits_one_max_size_copy(tmp_path, monkeypatch, ample_disk):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    added = MAX_FIXTURE_BYTES + 128 * 1024 + 4096  # source + lineage + transaction
    assert added <= admission.MAX_ACTIVE_COPY_BYTES
    with run("c") as context:
        with admission.admit_run_copy(context, added) as reserved:
            assert reserved.added_bytes == added
    with run("d") as context:
        with pytest.raises(vault.VaultQuotaExceeded, match="budget"):
            with admission.admit_run_copy(context, admission.MAX_ACTIVE_COPY_BYTES + 1):
                pytest.fail("over-budget copy was admitted")
