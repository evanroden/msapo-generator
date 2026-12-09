"""Synthetic first-picker bounded reads and replacement identity."""

from hashlib import sha256
from io import BytesIO

from docx import Document
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_entry_pending as pending
from app import monthly_report_entry_upload as entry


TOKEN = "6" * 32
APP = '''
import streamlit as st
from app.monthly_report_entry_upload import render_first_upload
upload, stage, _ = render_first_upload(lambda key, value: key, (), "66666666666666666666666666666666")
st.session_state["synthetic_stage_digest"] = stage[2].sha256 if stage else ""
st.session_state["synthetic_downstream_count"] = st.session_state.get("synthetic_downstream_count", 0) + 1
'''


def _docx(text):
    document = Document()
    document.add_heading("Synthetic monthly report", 0)
    document.add_heading("Activity Summary", 1)
    document.add_paragraph(text)
    output = BytesIO()
    document.save(output)
    return output.getvalue()


class BoundedUpload(BytesIO):
    name = "synthetic-report.docx"

    def __init__(self, data, *, reject_full_read):
        super().__init__(data)
        self.size = len(data)
        self.reject_full_read = reject_full_read
        self.largest_read = 0

    def getvalue(self):
        if self.reject_full_read:
            raise AssertionError("The first picker materialized the whole upload")
        return super().getvalue()

    def read(self, size=-1):
        assert 0 < size <= 1024 * 1024
        self.largest_read = max(self.largest_read, size)
        return super().read(size)


def _app(monkeypatch, tmp_path, selected):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(entry.st, "file_uploader", lambda *args, **kwargs: selected["upload"])
    monkeypatch.setattr(entry, "inferred_contracts", lambda inspection, contracts: ())
    return AppTest.from_string(APP, default_timeout=40).run()


def test_first_picker_reads_upload_in_bounded_chunks(monkeypatch, tmp_path):
    raw = _docx("Synthetic activity for a streamed upload.")
    upload = BoundedUpload(raw, reject_full_read=True)
    app = _app(monkeypatch, tmp_path, {"upload": upload})
    assert not app.exception
    assert app.session_state["synthetic_stage_digest"] == sha256(raw).hexdigest()
    assert 0 < upload.largest_read <= 1024 * 1024
    record = pending.read_pending(TOKEN)
    assert record and record["digest"] == sha256(raw).hexdigest()
    assert pending.pending_source(TOKEN, record).read_bytes() == raw


def test_changed_bytes_during_staging_do_not_replace_prior_review(monkeypatch, tmp_path):
    old = _docx("Synthetic prior activity.")
    selected_bytes = _docx("Synthetic requested replacement.")
    changed_bytes = _docx("Synthetic changed replacement.")
    selected = {"upload": BoundedUpload(old, reject_full_read=False), "swap": False}
    actual_stage = entry._stage

    def change_during_stage(upload, **kwargs):
        if selected["swap"]:
            selected["swap"] = False
            upload.seek(0)
            upload.truncate()
            upload.write(changed_bytes)
            upload.size = len(changed_bytes)
            upload.seek(0)
        return actual_stage(upload, **kwargs)

    monkeypatch.setattr(entry, "_stage", change_during_stage)
    app = _app(monkeypatch, tmp_path, selected)
    assert not app.exception
    prior = app.session_state[entry.ENTRY_STAGE]
    assert prior[2].sha256 == sha256(old).hexdigest()

    selected.update(upload=BoundedUpload(selected_bytes, reject_full_read=False), swap=True)
    app.run()
    assert not app.exception
    assert prior[1].is_file() and prior[1].read_bytes() == old
    assert app.session_state[entry.ENTRY_STAGE] == prior
    assert app.session_state["synthetic_stage_digest"] == ""
    assert any("changed" in item.value.lower() for item in app.warning)
    record = pending.read_pending(TOKEN)
    assert record and record["source"] is None and record["notice"]
    assert record["digest"] == sha256(changed_bytes).hexdigest()


@pytest.mark.parametrize("size,accepted", [(1023, True), (1024, True), (1025, False)])
def test_streamed_digest_enforces_actual_size_despite_understated_metadata(monkeypatch, size, accepted):
    monkeypatch.setattr(entry, "MAX_DOCX_BYTES", 1024)
    raw = b"s" * size
    upload = BoundedUpload(raw, reject_full_read=True)
    upload.size = 1
    if accepted:
        assert entry._upload_digest(upload) == sha256(raw).hexdigest()
    else:
        with pytest.raises(ValueError, match="limit"):
            entry._upload_digest(upload)
    assert upload.tell() == 0


def test_unreadable_replacement_keeps_review_and_stops_downstream(monkeypatch, tmp_path):
    old = _docx("Synthetic earlier activity.")
    selected = {"upload": BoundedUpload(old, reject_full_read=True)}
    app = _app(monkeypatch, tmp_path, selected)
    assert not app.exception
    prior = app.session_state[entry.ENTRY_STAGE]
    downstream_runs = app.session_state["synthetic_downstream_count"]

    class Unreadable(BoundedUpload):
        name = "/synthetic-private/selected.docx"

        def read(self, size=-1):
            raise OSError("Synthetic read failure")

    selected["upload"] = Unreadable(b"synthetic unreadable", reject_full_read=True)
    app.run()
    assert not app.exception
    assert app.session_state[entry.ENTRY_STAGE] == prior
    assert prior[1].read_bytes() == old
    assert app.session_state["synthetic_downstream_count"] == downstream_runs
    assert any("could not read" in item.value.lower() for item in app.warning)
    assert any(item.value == "File: selected.docx" for item in app.text)
    assert all("synthetic-private" not in item.value for item in app.warning)


def test_late_first_picker_result_cannot_replace_newer_tab(monkeypatch, tmp_path):
    """A newer tab publishes while the first picker is still staging."""
    first = _docx("Synthetic earlier selection.")
    second = _docx("Synthetic later selection.")
    old = BoundedUpload(first, reject_full_read=False)
    new = BoundedUpload(second, reject_full_read=False)
    old.name, new.name = "synthetic-old.docx", "synthetic-new.docx"
    selected = {"upload": old, "published_new": False}
    real_stage = entry._stage

    def staged(upload, **kwargs):
        if upload is old and not selected["published_new"]:
            selected["published_new"] = True
            directory = pending.stage_directory(TOKEN)
            newer = real_stage(new, directory=directory)
            pending.record_staged(TOKEN, digest=newer[2].sha256,
                                  filename=new.name, source=newer[1])
        return real_stage(upload, **kwargs)

    monkeypatch.setattr(entry, "_stage", staged)
    app = _app(monkeypatch, tmp_path, selected)
    assert not app.exception
    record = pending.read_pending(TOKEN)
    assert record and record["digest"] == sha256(second).hexdigest()
    assert pending.pending_source(TOKEN, record).read_bytes() == second
    assert app.session_state["synthetic_stage_digest"] == ""
    assert any("newer" in item.value.lower() for item in app.warning)


def test_newer_selection_blocks_old_result_before_newer_stage_finishes(monkeypatch, tmp_path):
    """A newer selection owns publication even before it finishes parsing."""
    raw = _docx("Synthetic earlier selection awaiting analysis.")
    upload = BoundedUpload(raw, reject_full_read=False)
    real_stage = entry._stage

    def staged(selected, **kwargs):
        pending.begin_selection(TOKEN)
        return real_stage(selected, **kwargs)

    monkeypatch.setattr(entry, "_stage", staged)
    app = _app(monkeypatch, tmp_path, {"upload": upload})
    assert not app.exception
    assert pending.read_pending(TOKEN) is None
    assert app.session_state["synthetic_stage_digest"] == ""
    assert any("newer" in item.value.lower() for item in app.warning)
    assert not list(pending.pending_directory(TOKEN).glob("stage-*"))


def test_newer_selection_during_hash_blocks_the_earlier_result(monkeypatch, tmp_path):
    raw = _docx("Synthetic selection with a slow initial read.")

    class InterruptedUpload(BoundedUpload):
        def read(self, size=-1):
            if not hasattr(self, "interrupted"):
                self.interrupted = True
                pending.begin_selection(TOKEN)
            return super().read(size)

    app = _app(monkeypatch, tmp_path,
               {"upload": InterruptedUpload(raw, reject_full_read=False)})
    assert not app.exception
    assert pending.read_pending(TOKEN) is None
    assert app.session_state["synthetic_stage_digest"] == ""
    assert any("newer" in item.value.lower() for item in app.warning)


def test_late_failed_analysis_does_not_replace_newer_tab(monkeypatch, tmp_path):
    old = BoundedUpload(_docx("Synthetic older report."), reject_full_read=False)
    new_bytes = _docx("Synthetic newer report.")
    new = BoundedUpload(new_bytes, reject_full_read=False)
    real_stage = entry._stage

    def fail_old_after_newer(selected, **kwargs):
        directory = pending.stage_directory(TOKEN)
        newer = real_stage(new, directory=directory)
        pending.record_staged(TOKEN, digest=newer[2].sha256,
                              filename="new.docx", source=newer[1])
        raise ValueError("Synthetic failed earlier analysis")

    monkeypatch.setattr(entry, "_stage", fail_old_after_newer)
    app = _app(monkeypatch, tmp_path, {"upload": old})
    assert not app.exception
    record = pending.read_pending(TOKEN)
    assert record and record["filename"] == "new.docx"
    assert pending.pending_source(TOKEN, record).read_bytes() == new_bytes
    assert app.session_state["synthetic_stage_digest"] == ""
    assert app.warning


def test_selection_lock_failure_refuses_analysis_without_changing_prior(monkeypatch, tmp_path):
    raw = _docx("Synthetic selected report.")
    monkeypatch.setattr(pending, "begin_selection", lambda token: (_ for _ in ()).throw(
        OSError("Synthetic lock failure")))
    app = _app(monkeypatch, tmp_path, {"upload": BoundedUpload(raw, reject_full_read=False)})
    assert not app.exception
    assert any("recovery copy" in item.value.lower() for item in app.warning)
    assert pending.read_pending(TOKEN) is None


def test_selection_lock_failure_offers_retry_without_reselecting_file(monkeypatch, tmp_path):
    raw = _docx("Synthetic selected report after a temporary lock failure.")
    upload = BoundedUpload(raw, reject_full_read=False)
    real_begin = pending.begin_selection
    state = {"fail": True}

    def temporary_failure(token):
        if state["fail"]:
            raise OSError("Synthetic temporary lock failure")
        return real_begin(token)

    monkeypatch.setattr(pending, "begin_selection", temporary_failure)
    app = _app(monkeypatch, tmp_path, {"upload": upload})
    assert not app.exception
    retry = next(button for button in app.button if button.label == "Retry report analysis")
    state["fail"] = False
    retry.click().run()
    assert not app.exception
    assert app.session_state["synthetic_stage_digest"] == sha256(raw).hexdigest()
    record = pending.read_pending(TOKEN)
    assert record and pending.pending_source(TOKEN, record).read_bytes() == raw


def test_newer_pending_selection_survives_old_rejection_and_cancellation(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    older = pending.begin_selection(TOKEN)
    newer = pending.begin_selection(TOKEN)
    assert older != newer
    assert pending.record_rejected(TOKEN, digest="a" * 64, filename="old.docx",
                                   notice="Synthetic rejection", selection=older) is None
    pending.cancel_selection(TOKEN, older)
    assert pending.read_pending(TOKEN) is None
    assert pending.record_rejected(TOKEN, digest="b" * 64, filename="new.docx",
                                   notice="Synthetic rejection", selection=newer)
    assert pending.read_pending(TOKEN)["filename"] == "new.docx"


def test_cancelled_selection_cannot_publish_a_late_rejection(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    selection = pending.begin_selection(TOKEN)
    pending.cancel_selection(TOKEN, selection)
    assert pending.record_rejected(TOKEN, digest="a" * 64, filename="old.docx",
                                   notice="Synthetic rejection", selection=selection) is None
    assert pending.read_pending(TOKEN) is None
