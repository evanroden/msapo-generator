"""Synthetic native chooser coverage for the Monthly source editors."""
from hashlib import sha256
from io import BytesIO

import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_sources as sources, monthly_report_upload_ui as ui
from app.monthly_report_model import synthetic_profiles
from app.monthly_report_streamed_upload import ingest_uploaded_selection
from test_monthly_report_section_uploads import APP as SECTION_APP
from test_monthly_source_intake_recovery import APP as MANAGED_APP


class BoundedUpload(BytesIO):
    def __init__(self, name, data):
        super().__init__(data)
        self.name = name
        self.broken = False
        self.largest_read = 0

    def getvalue(self):
        raise AssertionError("The editor copied the whole chooser file")

    def read(self, size=-1):
        assert 0 <= size <= 1024 * 1024
        self.largest_read = max(self.largest_read, size)
        if self.broken:
            raise OSError("synthetic chooser failure")
        return super().read(size)


class ChangingUpload(BoundedUpload):
    def __init__(self, name, before, after):
        super().__init__(name, before)
        self.after = after
        self.starts = 0

    def seek(self, offset, whence=0):
        if offset == 0 and whence == 0:
            self.starts += 1
            # First seek starts the fingerprint; the second restores its
            # cursor; the third is the beginning of the staged copy.
            if self.starts == 3:
                super().seek(0)
                super().truncate()
                super().write(self.after)
        return super().seek(offset, whence)


@pytest.mark.parametrize("managed", [True, False])
def test_editor_streams_current_selection_once_and_keeps_original(monkeypatch, tmp_path, managed):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    raw = b"Water treatment synthetic source for review."
    upload = BoundedUpload("source.txt", raw)
    label = "Add source files" if managed else "Service report files"
    monkeypatch.setattr(ui.st, "file_uploader", lambda name, *a, **k: [upload] if name == label else [])
    original = sources.ingest
    parsed = []

    def counted(profile, name, raw_, **kwargs):
        parsed.append(name)
        return original(profile, name, raw_, **kwargs)

    monkeypatch.setattr(sources, "ingest", counted)
    app = AppTest.from_string(MANAGED_APP if managed else SECTION_APP, default_timeout=35).run()
    assert not app.exception
    found = app.session_state["sources" if managed else "test_sources"]
    assert len(found) == 1 and found[0].sha256 == sha256(raw).hexdigest()
    assert sources.source_bytes(synthetic_profiles()[0], found[0]) == raw
    assert parsed == ["source.txt"]
    assert 0 < upload.largest_read <= 1024 * 1024
    app.run()
    assert not app.exception and parsed == ["source.txt"]


def test_changed_chooser_is_rejected_before_source_storage(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    before, after = b"Original synthetic content", b"Changed synthetic content"
    upload = ChangingUpload("changing.txt", before, after)
    monkeypatch.setattr(ui.st, "file_uploader", lambda name, *a, **k:
                        [upload] if name == "Add source files" else [])
    app = AppTest.from_string(MANAGED_APP, default_timeout=35).run()
    assert not app.exception and not app.session_state["sources"]
    assert any("changed while" in warning.value for warning in app.warning)
    profile = synthetic_profiles()[0]
    assert not sources._path(profile, sha256(before).hexdigest(), ".txt").exists()
    assert not sources._path(profile, sha256(after).hexdigest(), ".txt").exists()


def test_unreadable_file_keeps_siblings_and_removed_tombstone(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    removed_raw = b"Synthetic original intentionally removed."
    good_raw = b"Synthetic sibling remains available."
    removed = BoundedUpload("removed.txt", removed_raw)
    good = BoundedUpload("good.txt", good_raw)
    removed.broken = True
    monkeypatch.setattr(ui.st, "file_uploader", lambda name, *a, **k:
                        [removed, good] if name == "Add source files" else [])
    app = AppTest.from_string(MANAGED_APP, default_timeout=35)
    key = "intake_evidence_structured_activity_summary"
    removed_id = sha256(removed_raw).hexdigest()
    app.session_state[key + "_removed_selection_ids"] = (removed_id,)
    app.run()
    assert not app.exception
    assert [item.sha256 for item in app.session_state["sources"]] == [sha256(good_raw).hexdigest()]
    assert any("Could not read removed.txt" in warning.value for warning in app.warning)
    assert app.session_state[key + "_failed_original"]
    assert removed_id in app.session_state[key + "_removed_selection_ids"]
    removed.broken = False
    app.run()
    assert not app.exception
    assert [item.sha256 for item in app.session_state["sources"]] == [sha256(good_raw).hexdigest()]
    assert removed_id in app.session_state[key + "_removed_selection_ids"]


def test_expected_hashes_must_match_selection_before_any_ingestion(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    calls = []
    monkeypatch.setattr(sources, "ingest_batch", lambda *args: calls.append(args))
    with pytest.raises(ValueError, match="identities"):
        ingest_uploaded_selection(synthetic_profiles()[0], [BoundedUpload("a.txt", b"a")],
                                  expected_hashes=())
    assert calls == []


def test_no_failure_does_not_rehash_files_for_retry_controls(monkeypatch):
    from app import monthly_report_source_recovery_ui as recovery_ui
    from app.monthly_report_model import ReportPeriod

    state = {"fixture_failed_original": True}
    monkeypatch.setattr(recovery_ui.st, "session_state", state)
    monkeypatch.setattr(recovery_ui, "failed_source_retries", lambda *args: pytest.fail(
        "Successful selections should not be hashed again for retry controls"))
    upload = BoundedUpload("source.txt", b"Synthetic source")
    result = recovery_ui.render_failed_file_retries(
        synthetic_profiles()[0], ReportPeriod(2026, 9), 0, "fixture",
        ((upload.name, upload),), (), messages=("Duplicate skipped: source.txt",))
    assert result is None and not state["fixture_failed_original"]


@pytest.mark.parametrize('managed', [True, False])
def test_partial_email_attachment_stays_visible_with_recovery_guidance(monkeypatch, tmp_path, managed):
    from email.message import EmailMessage
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    email = EmailMessage()
    email['Subject'] = 'Synthetic inspection'
    email.set_content('Synthetic message')
    email.add_attachment(b'unsupported synthetic attachment', maintype='application',
                         subtype='octet-stream', filename='attachment.bin')
    upload = BoundedUpload('synthetic.eml', email.as_bytes())
    label = 'Add source files' if managed else 'Service report files'
    monkeypatch.setattr(ui.st, 'file_uploader', lambda name, *a, **k: [upload] if name == label else [])
    app = AppTest.from_string(MANAGED_APP if managed else SECTION_APP, default_timeout=35).run()
    assert not app.exception
    sources_key = 'sources' if managed else 'test_sources'
    assert len(app.session_state[sources_key]) == 1
    assert any('attachment.bin' in warning.value and 'separate file' in warning.value
               for warning in app.warning)
    app.run()
    assert not app.exception
    assert any('attachment.bin' in warning.value for warning in app.warning)
