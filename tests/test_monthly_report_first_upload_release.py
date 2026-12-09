"""Synthetic first-picker staging can release only its own upload bytes."""

from hashlib import sha256
from io import BytesIO

from docx import Document
import pytest
from streamlit.proto.Common_pb2 import FileURLs
from streamlit.runtime.scriptrunner import get_script_run_ctx
from streamlit.runtime.uploaded_file_manager import UploadedFile, UploadedFileRec
from streamlit.testing.v1 import AppTest

from app import monthly_report_entry_pending as pending
from app import monthly_report_entry_upload as entry


TOKEN = "8" * 32
APP = '''
import streamlit as st
from app.monthly_report_entry_upload import render_first_upload
upload, stage, _ = render_first_upload(lambda key, value: key, (), "88888888888888888888888888888888")
st.session_state["synthetic_digest"] = stage[2].sha256 if stage else ""
'''


@pytest.fixture(autouse=True)
def _exercise_release_with_small_synthetic_files(monkeypatch):
    monkeypatch.setattr(entry, "_RELEASE_MIN_BYTES", 1, raising=False)


def _report(text):
    document = Document()
    document.add_heading("Synthetic monthly report", 0)
    document.add_heading("Activity Summary", 1)
    document.add_paragraph(text)
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def test_completed_first_stage_releases_only_its_own_upload(monkeypatch, tmp_path):
    raw = _report("Synthetic selected report.")
    sibling = _report("Synthetic unrelated upload.")
    record = UploadedFileRec("synthetic-selected", "selected.docx",
                             "application/vnd.openxmlformats-officedocument.wordprocessingml.document", raw)
    other = UploadedFileRec("synthetic-sibling", "sibling.docx", record.type, sibling)
    upload = UploadedFile(record, FileURLs())
    context = {}

    def select(*args, **kwargs):
        ctx = get_script_run_ctx()
        context.update(manager=ctx.uploaded_file_mgr, session=ctx.session_id)
        if kwargs["key"] == entry.ENTRY_UPLOAD_KEY:
            ctx.uploaded_file_mgr.add_file(ctx.session_id, record)
            ctx.uploaded_file_mgr.add_file(ctx.session_id, other)
            return upload
        return None

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(entry.st, "file_uploader", select)
    monkeypatch.setattr(entry, "inferred_contracts", lambda inspection, contracts: ())
    app = AppTest.from_string(APP, default_timeout=40).run()
    assert not app.exception
    assert app.session_state["synthetic_digest"] == sha256(raw).hexdigest()
    assert app.session_state[entry.ENTRY_EPOCH] == 1
    assert context["manager"].get_files(context["session"], [record.file_id]) == []
    assert context["manager"].get_files(context["session"], [other.file_id]) == [other]
    assert context["manager"]._file_count == 1
    assert context["manager"]._total_bytes == len(sibling)
    saved = pending.read_pending(TOKEN)
    assert saved and pending.pending_source(TOKEN, saved).read_bytes() == raw


def test_newer_record_with_the_same_file_id_is_never_released(monkeypatch, tmp_path):
    raw = _report("Synthetic earlier selection.")
    content_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    older = UploadedFileRec("synthetic-shared-id", "old.docx", content_type, raw)
    newer = UploadedFileRec("synthetic-shared-id", "new.docx", content_type, raw)
    upload = UploadedFile(older, FileURLs())
    context = {}
    real_stage = entry._stage

    def select(*args, **kwargs):
        ctx = get_script_run_ctx()
        context.update(manager=ctx.uploaded_file_mgr, session=ctx.session_id)
        if not context.get("registered"):
            context["registered"] = True
            ctx.uploaded_file_mgr.add_file(ctx.session_id, older)
        return upload

    def replace_during_stage(selected, **kwargs):
        result = real_stage(selected, **kwargs)
        context["manager"].add_file(context["session"], newer)
        return result

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(entry.st, "file_uploader", select)
    monkeypatch.setattr(entry, "inferred_contracts", lambda inspection, contracts: ())
    monkeypatch.setattr(entry, "_stage", replace_during_stage)
    app = AppTest.from_string(APP, default_timeout=40).run()
    assert not app.exception
    assert app.session_state["synthetic_digest"] == sha256(raw).hexdigest()
    records = context["manager"].get_files(context["session"], [newer.file_id])
    assert len(records) == 1 and records[0] is newer


def test_a_new_selection_replaces_a_released_first_stage(monkeypatch, tmp_path):
    old_raw, new_raw = _report("Synthetic first report."), _report("Synthetic replacement.")
    older = UploadedFileRec("synthetic-old", "old.docx", "application/docx", old_raw)
    newer = UploadedFileRec("synthetic-new", "new.docx", "application/docx", new_raw)
    uploads = {0: UploadedFile(older, FileURLs()), 1: UploadedFile(newer, FileURLs())}
    selected = {"index": 0}
    context = {"registered": set()}

    def select(*args, **kwargs):
        ctx = get_script_run_ctx()
        context.update(manager=ctx.uploaded_file_mgr, session=ctx.session_id)
        index = selected["index"]
        expected_key = entry.ENTRY_UPLOAD_KEY + (f"_v{index}" if index else "")
        if kwargs["key"] != expected_key:
            return None
        record = (older, newer)[index]
        if record.file_id not in context["registered"]:
            context["registered"].add(record.file_id)
            ctx.uploaded_file_mgr.add_file(ctx.session_id, record)
        return uploads[index]

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(entry.st, "file_uploader", select)
    monkeypatch.setattr(entry, "inferred_contracts", lambda inspection, contracts: ())
    app = AppTest.from_string(APP, default_timeout=40).run()
    assert not app.exception
    first = app.session_state[entry.ENTRY_STAGE][1]
    assert first.read_bytes() == old_raw
    selected["index"] = 1
    app.run()
    assert not app.exception
    assert app.session_state["synthetic_digest"] == sha256(new_raw).hexdigest()
    assert not first.exists()
    record = pending.read_pending(TOKEN)
    assert record and pending.pending_source(TOKEN, record).read_bytes() == new_raw
    assert context["manager"].get_files(context["session"], [older.file_id, newer.file_id]) == []


def test_released_stage_can_be_removed_from_first_picker(monkeypatch, tmp_path):
    raw = _report("Synthetic report to remove from review.")
    record = UploadedFileRec("synthetic-remove", "remove.docx", "application/docx", raw)
    upload = UploadedFile(record, FileURLs())

    def select(*args, **kwargs):
        ctx = get_script_run_ctx()
        if kwargs["key"] == entry.ENTRY_UPLOAD_KEY:
            ctx.uploaded_file_mgr.add_file(ctx.session_id, record)
            return upload
        return None

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(entry.st, "file_uploader", select)
    monkeypatch.setattr(entry, "inferred_contracts", lambda inspection, contracts: ())
    app = AppTest.from_string(APP, default_timeout=40).run()
    assert not app.exception
    source = app.session_state[entry.ENTRY_STAGE][1]
    button = next(button for button in app.button if button.label == "Remove this report")
    button.click().run()
    assert not app.exception
    assert app.session_state["synthetic_digest"] == ""
    assert not source.exists()
    assert pending.read_pending(TOKEN) is None


def test_failed_durable_publication_keeps_the_selected_upload(monkeypatch, tmp_path):
    raw = _report("Synthetic selection awaiting retry.")
    record = UploadedFileRec("synthetic-retry", "retry.docx", "application/docx", raw)
    upload = UploadedFile(record, FileURLs())
    context = {}

    def select(*args, **kwargs):
        ctx = get_script_run_ctx()
        context.update(manager=ctx.uploaded_file_mgr, session=ctx.session_id)
        if not context.get("registered"):
            context["registered"] = True
            ctx.uploaded_file_mgr.add_file(ctx.session_id, record)
        return upload

    def refuse(*args, **kwargs):
        raise OSError("Synthetic durable publication failure")

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(entry.st, "file_uploader", select)
    monkeypatch.setattr(entry, "inferred_contracts", lambda inspection, contracts: ())
    monkeypatch.setattr(pending, "record_staged", refuse)
    app = AppTest.from_string(APP, default_timeout=40).run()
    assert not app.exception
    assert app.session_state["synthetic_digest"] == ""
    assert any(button.label == "Retry report analysis" for button in app.button)
    assert context["manager"].get_files(context["session"], [record.file_id]) == [record]


def test_unrecognized_streamlit_version_keeps_the_record(monkeypatch):
    from types import SimpleNamespace
    from streamlit.runtime.memory_uploaded_file_manager import MemoryUploadedFileManager
    from app import monthly_report_upload_release as release

    raw = b"synthetic upload"
    record = UploadedFileRec("synthetic-file", "report.docx", "application/docx", raw)
    upload = UploadedFile(record, FileURLs())
    manager = MemoryUploadedFileManager("/synthetic-upload")
    manager.add_file("synthetic-session", record)
    context = SimpleNamespace(session_id="synthetic-session", uploaded_file_mgr=manager)
    monkeypatch.setattr(release, "get_script_run_ctx", lambda **kwargs: context)
    monkeypatch.setattr(release.st, "__version__", "99.0.0")
    assert release.capture_uploaded_record(upload) is None
    assert manager.get_files("synthetic-session", [record.file_id]) == [record]


def test_digest_mismatch_keeps_the_captured_record(monkeypatch):
    from types import SimpleNamespace
    from streamlit.runtime.memory_uploaded_file_manager import MemoryUploadedFileManager
    from app import monthly_report_upload_release as release

    raw = b"synthetic upload"
    record = UploadedFileRec("synthetic-file", "report.docx", "application/docx", raw)
    upload = UploadedFile(record, FileURLs())
    manager = MemoryUploadedFileManager("/synthetic-upload")
    manager.add_file("synthetic-session", record)
    context = SimpleNamespace(session_id="synthetic-session", uploaded_file_mgr=manager)
    monkeypatch.setattr(release, "get_script_run_ctx", lambda **kwargs: context)
    captured = release.capture_uploaded_record(upload)
    assert captured is not None
    assert not release.release_captured_record(captured, sha256(b"different").hexdigest())
    assert manager.get_files("synthetic-session", [record.file_id]) == [record]


def test_concurrent_replacement_waits_for_release_and_survives(monkeypatch):
    import threading
    from types import SimpleNamespace
    from streamlit.runtime.memory_uploaded_file_manager import MemoryUploadedFileManager
    from app import monthly_report_upload_release as release

    raw = b"synthetic earlier upload"
    record = UploadedFileRec("synthetic-id", "old.docx", "application/docx", raw)
    newer = UploadedFileRec("synthetic-id", "new.docx", "application/docx", b"synthetic replacement")
    manager = MemoryUploadedFileManager("/synthetic-upload")
    manager.add_file("synthetic-session", record)
    context = SimpleNamespace(session_id="synthetic-session", uploaded_file_mgr=manager)
    monkeypatch.setattr(release, "get_script_run_ctx", lambda **kwargs: context)
    captured = release.capture_uploaded_record(UploadedFile(record, FileURLs()))
    digest = sha256(raw).hexdigest()
    hashing, resume, written = threading.Event(), threading.Event(), threading.Event()
    results, errors = [], []

    def paused_sha256(data):
        hashing.set()
        if not resume.wait(5):
            raise AssertionError("Synthetic release rendezvous timed out")
        return sha256(data)

    monkeypatch.setattr(release, "hashlib", SimpleNamespace(sha256=paused_sha256))

    def retire():
        try:
            results.append(release.release_captured_record(captured, digest))
        except BaseException as exc:
            errors.append(exc)

    def replace():
        try:
            manager.add_file("synthetic-session", newer)
        except BaseException as exc:
            errors.append(exc)
        finally:
            written.set()

    first, second = threading.Thread(target=retire), threading.Thread(target=replace)
    first.start()
    try:
        assert hashing.wait(5)
        second.start()
        blocked_until_release = not written.wait(0.2)
    finally:
        resume.set()
        first.join(5)
        if second.ident is not None:
            second.join(5)
    assert not first.is_alive() and not second.is_alive()
    assert not errors, errors
    assert blocked_until_release and results == [True]
    assert manager.get_files("synthetic-session", [newer.file_id]) == [newer]
