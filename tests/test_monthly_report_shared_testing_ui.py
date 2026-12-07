"""Shared route UI checks use invented native DOCX bytes and isolated storage."""
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from random import Random
import struct
import sys
from threading import Event
import tracemalloc
from types import SimpleNamespace
import zlib
from zipfile import ZIP_STORED, ZipFile

from docx import Document
from docx.shared import Inches
from PIL import Image
import pytest
import requests
from streamlit.testing.v1 import AppTest

from app import memory
from app import monthly_report_fixture_admission as admission
from app import monthly_report_fixture_runs as runs
from app import monthly_report_library as report_library
from app import monthly_report_shared_testing_ui as ui
from app import monthly_report_testing as testing
from app.monthly_report_fixture_vault import ExpectedSection, FixtureMetadata, ReportIdentity
from app.monthly_report_shared_fixtures import SharedFixtureLibrary
from app.monthly_report_model import ReportPeriod


TOKEN_A = "c" * 32
TOKEN_B = "d" * 32


def _write_large_native_docx(path: Path) -> None:
    """Write three referenced, invented PNG images without holding them in RAM."""
    document = Document()
    document.add_heading("Synthetic Site A", 0)
    document.add_paragraph("October 2026 Monthly Report")
    document.add_heading("2 Monthly Activity Summary", 1)
    document.add_paragraph("Synthetic work remains editable.")
    for number in range(3):
        placeholder = BytesIO()
        Image.new("RGB", (2, 2), (number * 80, 24, 100)).save(placeholder, "PNG")
        placeholder.seek(0)
        document.add_picture(placeholder, width=Inches(3))
    template = BytesIO()
    document.save(template)
    template.seek(0)

    def png_chunk(stream, kind, content):
        stream.write(struct.pack(">I", len(content)) + kind + content
                     + struct.pack(">I", zlib.crc32(kind + content) & 0xffffffff))

    def write_image(stream, seed):
        width, height = 4096, 2400
        stream.write(b"\x89PNG\r\n\x1a\n")
        png_chunk(stream, b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        encoder = zlib.compressobj(1)
        noise = Random(seed)
        for _ in range(height):
            compressed = encoder.compress(b"\0" + noise.randbytes(width * 3))
            if compressed:
                png_chunk(stream, b"IDAT", compressed)
        png_chunk(stream, b"IDAT", encoder.flush())
        png_chunk(stream, b"IEND", b"")

    with ZipFile(template) as source, ZipFile(path, "w", compression=ZIP_STORED) as package:
        for member in source.infolist():
            if member.filename.startswith("word/media/image") and member.filename.endswith(".png"):
                number = int(Path(member.filename).stem.removeprefix("image"))
                with package.open(member.filename, "w") as image:
                    write_image(image, number)
            else:
                package.writestr(member.filename, source.read(member.filename))


class _DiskBackedUpload:
    """A Streamlit-like upload that proves the UI never asks for all bytes."""

    def __init__(self, path: Path):
        self._stream = path.open("rb")
        self.name = "synthetic-large-starting-report.docx"
        self.size = path.stat().st_size

    def read(self, amount=-1):
        return self._stream.read(amount)

    def seek(self, offset, whence=0):
        return self._stream.seek(offset, whence)

    def getvalue(self):
        pytest.fail("The shared fixture uploader must stream this source instead of calling getvalue().")

    def close(self):
        self._stream.close()


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    document = Document()
    document.add_heading("Synthetic Site A", 0)
    document.add_paragraph("October 2026 Monthly Report")
    # Standing contact content populates the new report; the monthly
    # activity text below must start fresh and never carry over.
    document.add_heading("1 Organizational Chart", 1)
    grid = document.add_table(rows=2, cols=2)
    for row, values in zip(grid.rows, (("Role", "Name"), ("Site lead", "Synthetic Standing Contact"))):
        for cell, value in zip(row.cells, values):
            cell.text = value
    document.add_heading("2 Monthly Activity Summary", 1)
    document.add_paragraph("Inspected the synthetic pump in October 2026; follow-up is open.")
    output = BytesIO()
    document.save(output)
    original = output.getvalue()
    identity = ReportIdentity("Synthetic Testing Contract", ("synthetic-site-a",), "2026-10", ("Synthetic Site A",))
    metadata = FixtureMetadata(
        "Synthetic partial fixture", identity, identity, "AUTH03",
        "Keep current partial wording; do not invent completion.",
        (ExpectedSection("Contacts", includes=("Synthetic Standing Contact",)),
         ExpectedSection("Activity", excludes=("synthetic pump", "invented completion"))),
        "2026-10-13T16:00:00+00:00", True,
    )
    library = SharedFixtureLibrary(tmp_path)
    receipt = library.upload(original, metadata)
    return tmp_path, library, receipt, original


def _script(root, token):
    return f'''
from pathlib import Path
import streamlit as st
from app import memory
from app import monthly_report_testing as testing
from app import monthly_report_shared_testing_ui as ui
def field(key, default):
    st.session_state.setdefault(key, default)
    return key
with testing.isolated({token!r}):
    memory._data_dir()
    ui.render({token!r}, "UTC", field, lambda *_: None, Path({str(root)!r}))
'''


def test_delivered_callbacks_keep_first_pending_action_and_capture_reset_generation(monkeypatch):
    state = {}
    monkeypatch.setattr(ui.st, "session_state", state)
    ui._queue_upload()
    first = dict(state["_shared_fixture_pending"])
    ui._queue_upload()
    ui._queue_run("f" * 32, "1" * 32)
    assert state["_shared_fixture_pending"] == first
    state.clear()
    ui._queue_run("f" * 32, "1" * 32)
    request = dict(state["_shared_fixture_pending"])
    ui._queue_run(None, "2" * 32)
    assert state["_shared_fixture_pending"] == request
    assert request["fixture_id"] == "f" * 32 and request["generation"] == "1" * 32
    assert request["phase"] == "reset" and request["action"] == "start"


def test_expectations_remain_independent_explicit_records():
    result = ui._expectations("Activity | include | Original wording\nActivity | exclude | Fabricated work\nTraining | include | NR")
    assert result == (ExpectedSection("Activity", ("Original wording",), ("Fabricated work",)),
                      ExpectedSection("Training", ("NR",), ()))
    for malformed in ("", "Activity | maybe | wording", "Activity | include |", "include wording"):
        with pytest.raises(ValueError):
            ui._expectations(malformed)


def test_upload_metadata_stores_named_keys_titles_and_explicit_partial_confirmation(sample, monkeypatch):
    root, library, receipt, _original = sample
    state = {"_shared_fixture_upload_" + key: value for key, value in {
        "name": "Confirmed synthetic fixture", "contract": receipt.metadata.target.contract,
        "source_sites": "Synthetic Site A; Synthetic Site B", "target_sites": "Synthetic Site A; Synthetic Site B",
        "source_month": "2026-10", "target_month": "2026-10", "scenario": "AUTH03", "partial": True,
        "notes": "Preserve the incomplete work", "expectations": "Activity | exclude | Invented completion",
    }.items()}
    monkeypatch.setattr(ui.st, "session_state", state)
    with testing.isolated(TOKEN_A):
        memory._data_dir()
        metadata = ui._upload_metadata()
        assert metadata.target.sites == ("synthetic-site-a", "synthetic-site-b")
        assert metadata.target.site_titles == ("Synthetic Site A", "Synthetic Site B")
        profile = ui.target_profile(metadata)
        assert tuple(site.key for site in profile.facilities) == metadata.target.sites
        assert profile.scope_type == "multi_site"
        assert metadata.partial_file_confirmed is True


def test_upload_pending_action_commits_shared_original_without_preparing_a_report(sample, monkeypatch):
    root, library, receipt, original = sample

    class Upload:
        size = len(original)

        def __init__(self):
            self.stream = BytesIO(original)

        def read(self, amount=-1):
            return self.stream.read(amount)

        def seek(self, offset, whence=0):
            return self.stream.seek(offset, whence)

    state = {"_shared_fixture_upload_file": Upload()}
    monkeypatch.setattr(ui.st, "session_state", state)
    monkeypatch.setattr(ui, "_upload_metadata", lambda: replace(receipt.metadata, friendly_name="Coworker upload"))
    ui._queue_upload()
    with testing.isolated(TOKEN_A):
        isolated = memory._data_dir()
        ui._process_pending(library, TOKEN_A, root)
        assert runs.read_run_fixture(library, TOKEN_A) is None
        assert {path.name for path in isolated.iterdir()} == {testing._SENTINEL}
    assert "_shared_fixture_pending" not in state
    uploaded = state["_shared_fixture_upload_receipt"]
    assert library.download(uploaded) == original
    assert library.read(uploaded).receipt.metadata.friendly_name == "Coworker upload"


def test_shared_upload_streams_an_85mib_native_docx_without_getvalue(sample, monkeypatch, tmp_path):
    """The shared route streams a realistic-size native Starting Report."""
    root, library, receipt, _original = sample
    source = tmp_path / "synthetic-large-starting-report.docx"
    _write_large_native_docx(source)
    assert 84 * 1024 * 1024 < source.stat().st_size < 86 * 1024 * 1024
    upload = _DiskBackedUpload(source)
    state = {"_shared_fixture_upload_file": upload}
    monkeypatch.setattr(ui.st, "session_state", state)
    monkeypatch.setattr(ui, "_upload_metadata", lambda: replace(
        receipt.metadata, friendly_name="85 MiB synthetic streamed fixture"))
    ui._queue_upload()
    tracemalloc.start()
    try:
        with testing.isolated(TOKEN_A):
            memory._data_dir()
            ui._process_pending(library, TOKEN_A, root)
            fixture_id = state["_shared_fixture_upload_receipt"]
            saved = library.receipt(fixture_id)
            staged = runs.stage_fixture(library, fixture_id, TOKEN_A, ui.target_profile(saved.metadata))
            assert staged.source_path.stat().st_size == source.stat().st_size
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
        upload.close()
    assert saved.original_size == source.stat().st_size
    expected_hash = sha256()
    with source.open("rb") as source_bytes:
        for chunk in iter(lambda: source_bytes.read(1024 * 1024), b""):
            expected_hash.update(chunk)
    assert saved.original_sha256 == expected_hash.hexdigest()
    assert staged.inspection.sha256 == saved.original_sha256
    assert len([item for item in staged.inspection.items if item.kind == "image"
                and item.image_width == 4096 and item.image_height == 2400]) == 3
    observation = f"Synthetic DOCX: {saved.original_size} bytes; traced upload/staging peak: {peak} bytes"
    if sys.platform == "linux":
        import resource
        observation += f"; whole-process peak RSS: {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024} bytes"
    print(observation)
    assert peak < 16 * 1024 * 1024


def test_shared_upload_refuses_before_staging_when_disk_reserve_cannot_cover_both_copies(sample, monkeypatch):
    root, library, receipt, original = sample

    class Upload(BytesIO):
        size = len(original)

        def read(self, *_args):
            pytest.fail("The upload must be refused before creating a staged copy.")

    state = {"_shared_fixture_upload_file": Upload(original)}
    monkeypatch.setattr(ui.st, "session_state", state)
    monkeypatch.setattr(ui, "_upload_metadata", lambda: receipt.metadata)
    monkeypatch.setattr(admission.os, "fstatvfs", lambda _fd: SimpleNamespace(
        f_bavail=admission.MIN_FREE_BYTES + len(original), f_frsize=1))
    ui._queue_upload()
    ui._process_pending(library, TOKEN_A, root)
    assert "256 MiB" in state["_shared_fixture_error"]
    assert library.list().fixtures == (receipt,)
    assert library.download(receipt.fixture_id) == original


@pytest.mark.parametrize("delta", [-1, 1])
def test_shared_upload_rejects_a_changed_declared_size_without_altering_originals(sample, delta):
    _root, library, receipt, original = sample

    class Upload(BytesIO):
        size = len(original) + delta

    with pytest.raises(ValueError):
        library.upload_stream(Upload(original), receipt.metadata)
    assert library.list().fixtures == (receipt,)
    assert library.download(receipt.fixture_id) == original


def test_shared_upload_and_run_copy_serialize_the_disk_reservation(sample):
    _root, library, receipt, original = sample
    reading, release, admitted = Event(), Event(), Event()

    class PausedUpload(BytesIO):
        size = len(original)

        def read(self, amount=-1):
            if not reading.is_set():
                reading.set()
                assert release.wait(10), "The synthetic upload was not released."
            return super().read(amount)

    def upload():
        return library.upload_stream(PausedUpload(original), receipt.metadata)

    def reserve_run():
        with testing.isolated(TOKEN_B):
            memory._data_dir()
            context = runs._current_run(TOKEN_B)
            with admission.admit_run_copy(context, 1):
                admitted.set()

    with ThreadPoolExecutor(max_workers=2) as workers:
        pending_upload = workers.submit(upload)
        try:
            assert reading.wait(10)
            pending_run = workers.submit(reserve_run)
            assert not admitted.wait(0.3), "Run copy spent disk while upload staging held the lock."
        finally:
            release.set()
        new_receipt = pending_upload.result(timeout=20)
        pending_run.result(timeout=20)
    assert admitted.is_set()
    assert new_receipt.original_sha256 == receipt.original_sha256
    assert library.download(receipt.fixture_id) == original


def test_stale_start_for_another_selected_fixture_does_not_reset_or_import(sample, monkeypatch):
    """A pending click bound to an old selection cannot discard current work."""
    root, library, receipt, _ = sample
    state = {"_shared_fixture_selection": "f" * 32}
    assert receipt.fixture_id != state["_shared_fixture_selection"]
    monkeypatch.setattr(ui.st, "session_state", state)
    with testing.isolated(TOKEN_A):
        live = memory._data_dir()
        canary = live / "keep-this-current-run.txt"
        canary.write_text("Current unfinished work must survive the stale source click.")
        before = testing.generation()
        ui._queue_run(receipt.fixture_id, before)
        ui._process_pending(library, TOKEN_A, root)
        assert testing.generation() == before
        assert canary.read_text().startswith("Current unfinished work")
        assert runs.read_run_fixture(library, TOKEN_A) is None
    assert "_shared_fixture_pending" not in state
    assert "selected shared fixture changed" in state["_shared_fixture_error"]
    assert "No report was reset" in state["_shared_fixture_error"]


def test_old_reset_request_cannot_delete_a_new_generation(sample, monkeypatch):
    root, library, _receipt, _original = sample
    state = {"_shared_fixture_pending": {"action": "reset", "phase": "reset", "generation": "0" * 32}}
    monkeypatch.setattr(ui.st, "session_state", state)
    with testing.isolated(TOKEN_A):
        isolated = memory._data_dir()
        canary = isolated / "current-work.txt"
        canary.write_text("Synthetic current work")
        ui._process_pending(library, TOKEN_A, root)
        assert canary.read_text() == "Synthetic current work"
    assert "_shared_fixture_pending" not in state
    assert "changed" in state["_shared_fixture_error"]


def test_actual_starting_ui_two_sessions_refresh_and_scoped_reset(sample, monkeypatch):
    root, library, receipt, original = sample

    def no_external(*_args, **_kwargs):
        pytest.fail("Shared native fixture testing must not make external reader calls.")

    monkeypatch.setattr(requests.sessions.Session, "request", no_external)
    app = AppTest.from_string(_script(root, TOKEN_A), default_timeout=30).run()
    assert not app.exception
    assert any("without a login" in notice.value for notice in app.warning)
    app.button(key="_shared_fixture_start_" + receipt.fixture_id + "_" + receipt.original_sha256[:16]).click().run()
    assert not app.exception
    staged = app.session_state["_shared_fixture_staged"]
    assert staged.source_path.read_bytes() == original
    assert any(item.label == "Your name" for item in app.text_input)
    assert any("Site: Synthetic Site A" in caption.value for caption in app.caption)
    assert not list(staged.context.data_root.rglob("manifest.json"))  # No implicit import approval.
    assert "synthetic pump" in " ".join(item.text for item in staged.inspection.items)

    refreshed = AppTest.from_string(_script(root, TOKEN_A), default_timeout=30).run()
    assert not refreshed.exception
    assert refreshed.session_state["_shared_fixture_staged"].source_path == staged.source_path
    assert any(item.label == "Your name" for item in refreshed.text_input)

    coworker = AppTest.from_string(_script(root, TOKEN_B), default_timeout=30).run()
    assert not coworker.exception
    coworker.button(key="_shared_fixture_start_" + receipt.fixture_id + "_" + receipt.original_sha256[:16]).click().run()
    assert not coworker.exception
    other = coworker.session_state["_shared_fixture_staged"]
    assert other.context.scope != staged.context.scope
    assert other.source_path != staged.source_path
    assert other.source_path.read_bytes() == original
    refreshed.button(key="_shared_fixture_reset").click().run()
    assert not refreshed.exception
    assert not staged.source_path.exists()
    assert other.source_path.read_bytes() == original
    assert library.download(receipt.fixture_id) == original


def test_selected_fixture_changes_download_and_start_widget_identity(sample):
    """A reset/reselection must not serve bytes from a formerly selected DOCX.

    This is a widget identity regression. The Chromium/WebKit real download
    assertion independently verifies the actual served byte/hash payload.
    """
    root, library, receipt, original = sample
    second_doc = Document()
    second_doc.add_paragraph("A distinct SYNTHETIC source; no real client information.")
    stream = BytesIO()
    second_doc.save(stream)
    second = library.upload(
        stream.getvalue(),
        replace(receipt.metadata, friendly_name="Another synthetic original"),
    )
    assert second.original_sha256 != receipt.original_sha256
    app = AppTest.from_string(_script(root, TOKEN_A), default_timeout=30).run()
    assert not app.exception
    initial = app.session_state["_shared_fixture_selection"]
    before = next(x for x in app.get("download_button") if x.label == "Download unchanged original")
    first_action = next(x for x in app.button if x.label == "Start fresh test with this fixture")
    assert initial in {receipt.fixture_id, second.fixture_id}
    assert before.key.endswith(initial + "_" + library.read(initial).receipt.original_sha256[:16])
    assert first_action.key.endswith(initial + "_" + library.read(initial).receipt.original_sha256[:16])

    target = second.fixture_id if initial == receipt.fixture_id else receipt.fixture_id
    app.selectbox(key="_shared_fixture_selection").set_value(target).run()
    assert not app.exception
    assert app.session_state["_shared_fixture_selection"] == target
    after = next(x for x in app.get("download_button") if x.label == "Download unchanged original")
    next_action = next(x for x in app.button if x.label == "Start fresh test with this fixture")
    expected_key = target + "_" + library.read(target).receipt.original_sha256[:16]
    assert after.key.endswith(expected_key) and after.key != before.key
    assert next_action.key.endswith(expected_key) and next_action.key != first_action.key
    assert library.download(receipt.fixture_id) == original
    assert library.download(second.fixture_id) == stream.getvalue()


def test_fixture_page_defers_original_download_and_binds_it_to_the_selected_source(sample, monkeypatch):
    root, library, first, original = sample
    other_document = Document()
    other_document.add_paragraph("A different synthetic shared fixture.")
    output = BytesIO()
    other_document.save(output)
    second_original = output.getvalue()
    second = library.upload(second_original, replace(first.metadata, friendly_name="Other synthetic fixture"))
    callbacks = {}
    downloads = []
    actual_download = SharedFixtureLibrary.download
    actual_button = ui.st.download_button

    def observe_download(self, fixture_id, **kwargs):
        downloads.append(fixture_id)
        return actual_download(self, fixture_id, **kwargs)

    def observe_button(label, data, *args, **kwargs):
        if label == "Download unchanged original":
            callbacks[kwargs["key"]] = data
        return actual_button(label, data, *args, **kwargs)

    monkeypatch.setattr(SharedFixtureLibrary, "download", observe_download)
    monkeypatch.setattr(ui.st, "download_button", observe_button)
    app = AppTest.from_string(_script(root, TOKEN_A), default_timeout=30).run()
    assert not app.exception
    initial = app.session_state["_shared_fixture_selection"]
    initial_key = next(key for key in callbacks if initial in key)
    assert downloads == []
    assert callable(callbacks[initial_key])
    selected = second.fixture_id if initial == first.fixture_id else first.fixture_id
    app.selectbox(key="_shared_fixture_selection").set_value(selected).run()
    assert not app.exception
    selected_key = next(key for key in callbacks if selected in key)
    assert downloads == []
    assert callable(callbacks[selected_key])
    expected = {first.fixture_id: original, second.fixture_id: second_original}
    assert callbacks[initial_key]() == expected[initial]
    assert callbacks[selected_key]() == expected[selected]
    assert downloads == [initial, selected]


def test_hidden_ui_rejects_unbound_or_wrong_run_token_before_shared_access(sample):
    root, _library, _receipt, _original = sample
    with pytest.raises(ValueError, match="bind"):
        ui.render(TOKEN_A, "UTC", lambda key, value: key, lambda *_: None, root)
    with testing.isolated(TOKEN_A):
        memory._data_dir()
        with pytest.raises(ValueError, match="token"):
            ui.render(TOKEN_B, "UTC", lambda key, value: key, lambda *_: None, root)


def test_production_continue_import_and_manual_edits_survive_refresh_without_reimport(sample, monkeypatch):
    root, library, receipt, original = sample

    def no_external(*_args, **_kwargs):
        pytest.fail("Native Starting import and draft recovery must not call external readers.")

    monkeypatch.setattr(requests.sessions.Session, "request", no_external)
    app = AppTest.from_string(_script(root, TOKEN_A), default_timeout=30).run()
    app.button(key="_shared_fixture_start_" + receipt.fixture_id + "_" + receipt.original_sha256[:16]).click().run()
    staged = app.session_state["_shared_fixture_staged"]
    next(item for item in app.text_input if item.label == "Your name").input("Synthetic Reviewer").run()
    next(item for item in app.button if item.label == "Continue to this month’s updates").click().run()
    assert not app.exception and not app.error
    assert app.session_state["_shared_fixture_initial_review_finished"] is True
    assert staged.setup_stage_key not in app.session_state.filtered_state
    activity = next(item for item in app.text_area if item.label == "Activity summary")
    # Monthly work starts fresh: the fixture's activity text never
    # populates the new report; standing contact content does (asserted
    # on the imported draft below).
    assert activity.value == ""
    assert "synthetic pump" not in activity.value
    activity.input("My manually corrected synthetic Activity; follow-up remains open.").run()
    assert not app.exception and not app.error
    with testing.isolated(TOKEN_A):
        memory._data_dir()
        saved = report_library.load_profile(staged.profile.contract, staged.profile.key)
        imported = report_library.load_imported_draft(staged.profile.contract, staged.profile.key)
        assert saved.profile.key == staged.profile.key
        assert imported.period == ReportPeriod(2026, 10)
        contacts = next(b for b in imported.blocks if b.key == "contact_matrix")
        assert any("Synthetic Standing Contact" in cell
                   for table in contacts.extra_tables for row in table.rows for cell in row)
        assert not any("synthetic pump" in b.text for b in imported.blocks)
        assert report_library.imported_original(staged.profile.contract, staged.profile.key).read_bytes() == original
    refreshed = AppTest.from_string(_script(root, TOKEN_A), default_timeout=30).run()
    assert not refreshed.exception and not refreshed.error
    assert next(item for item in refreshed.text_area if item.label == "Activity summary").value == (
        "My manually corrected synthetic Activity; follow-up remains open.")
    assert not any(item.label == "Your name" for item in refreshed.text_input)
    assert staged.setup_stage_key not in refreshed.session_state.filtered_state
    assert library.download(receipt.fixture_id) == original


def test_second_reset_invalidates_pending_start_exact_generation(sample, monkeypatch):
    root, library, receipt, original = sample
    state = {}
    monkeypatch.setattr(ui.st, "session_state", state)

    class RerunRequested(Exception):
        pass

    def rerun():
        raise RerunRequested()

    monkeypatch.setattr(ui.st, "rerun", rerun)
    with testing.isolated(TOKEN_A):
        memory._data_dir()
        ui._queue_run(receipt.fixture_id, testing.generation())
        with pytest.raises(RerunRequested):
            ui._process_pending(library, TOKEN_A, root)
    pending = dict(state["_shared_fixture_pending"])
    assert pending["expected_generation"] != pending["generation"]
    with testing.isolated(TOKEN_A):
        memory._data_dir()
        assert testing.generation() == pending["expected_generation"]
        testing.reset(root)  # A second tab deliberately resets this new run.
    with testing.isolated(TOKEN_A):
        current = memory._data_dir()
        assert testing.generation() != pending["expected_generation"]
        ui._process_pending(library, TOKEN_A, root)
        assert runs.read_run_fixture(library, TOKEN_A) is None
        assert {path.name for path in current.iterdir()} == {testing._SENTINEL}
    assert "_shared_fixture_pending" not in state
    assert "reset again" in state["_shared_fixture_error"]
    assert library.download(receipt.fixture_id) == original


@pytest.mark.parametrize("change", ["contract", "month", "year", "sites"])
def test_target_drift_requires_explicit_restore_without_refilling_report_content(sample, monkeypatch, change):
    root, _library, receipt, _original = sample
    state = {"report_manual_text": "Keep my exact wording"}
    monkeypatch.setattr(ui.st, "session_state", state)
    with testing.isolated(TOKEN_A):
        memory._data_dir()
        profile = ui.target_profile(receipt.metadata)
        period = ReportPeriod(2026, 10)
        ui._seed_target(profile, period)
        assert ui._target_matches(profile, period)
        changed = {"contract": ("report_contract", "Other Contract"),
                   "month": ("report_month_number", 11), "year": ("report_year", 2027),
                   "sites": ("report_sites_synthetic-testing-contract_new_site", "Other Site")}[change]
        state[changed[0]] = changed[1]
        ui._seed_target(profile, period)
        assert state[changed[0]] == changed[1]  # A routine rerun never silently resets a selection.
        assert not ui._target_matches(profile, period)
        ui._seed_target(profile, period, force=True)  # Explicit Restore fixture target action.
        assert ui._target_matches(profile, period)
        assert state["report_manual_text"] == "Keep my exact wording"


def test_monthly_overview_step_spine_tracks_shared_isolated_editor(sample, monkeypatch):
    """The four overall links do not replace the existing section navigation."""
    import re
    from app.monthly_report_step_spine import (
        MONTHLY_STEPS, monthly_step_spine, monthly_step_states,
    )

    assert monthly_step_states() == ("current", "pending", "pending", "pending")
    assert monthly_step_states(report_ready=True) == (
        "complete", "current", "pending", "pending")
    assert monthly_step_states(report_ready=True, sources_ready=True) == (
        "complete", "complete", "current", "pending")
    assert monthly_step_states(report_ready=True, sources_ready=True,
                               sections_ready=True) == (
        "complete", "complete", "complete", "current")
    assert monthly_step_states(report_ready=True, sources_ready=True,
                               sections_ready=True, generated=True) == ("complete",) * 4
    assert 'aria-current="step"' not in monthly_step_spine(("complete",) * 4)
    assert monthly_step_states(report_ready=False, generated=True)[-1] == "pending"

    def no_external(*_args, **_kwargs):
        pytest.fail("Isolated monthly overview must not use an external reader.")

    monkeypatch.setattr(requests.sessions.Session, "request", no_external)
    root, _library, receipt, _original = sample
    app = AppTest.from_string(_script(root, TOKEN_A), default_timeout=30).run()
    app.button(key="_shared_fixture_start_" + receipt.fixture_id
               + "_" + receipt.original_sha256[:16]).click().run()

    def spine():
        markup = [element.value for element in app.markdown
                  if 'aria-label="Monthly report steps"' in element.value]
        assert len(markup) == 1
        return markup[0], tuple(re.findall(
            r'data-state="(complete|current|pending)"', markup[0]))

    start_markup, start_states = spine()
    assert start_states == ("current", "pending", "pending", "pending")
    assert start_markup.count('class="step-num"') == 4
    for anchor, _title, _summary in MONTHLY_STEPS:
        assert f'href="#{anchor}"' in start_markup

    next(item for item in app.text_input if item.label == "Your name").input(
        "Synthetic Reviewer").run()
    next(item for item in app.button
         if item.label == "Continue to this month’s updates").click().run()
    assert not app.exception and not app.error
    markup, states = spine()
    assert states[0] == "complete"
    assert states.count("current") == 1
    assert markup.count('class="step-num"') == 4
    assert "report sections; use the section pager below." in markup
    assert sum('class="epc-section-navigation"' in element.value
               for element in app.markdown) == 1
    for anchor in ("monthly-step-sections", "monthly-step-sources"):
        assert any(f'id="{anchor}"' in element.value for element in app.markdown)


def test_shared_picker_explains_saved_starting_report_original_limit():
    """A stored fixture can be larger than the original the report can save."""
    from app.monthly_report_import import MAX_DOCX_BYTES
    from app.monthly_report_shared_fixtures import MAX_FIXTURE_BYTES
    from app.monthly_report_upload_limits import MAX_SAVED_STARTING_REPORT_BYTES, byte_limit_label

    app = AppTest.from_string(
        'from app.monthly_report_shared_testing_ui import _render_upload\n_render_upload()'
    ).run()
    assert not app.exception
    captions = ' '.join(item.value for item in app.caption)
    saved = min(MAX_DOCX_BYTES, MAX_SAVED_STARTING_REPORT_BYTES)
    assert byte_limit_label(MAX_FIXTURE_BYTES) in captions
    assert f'saved Starting Report original is limited to {byte_limit_label(saved)}' in captions
