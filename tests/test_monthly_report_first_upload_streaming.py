"""The first Starting Report picker reads uploaded sources in bounded chunks."""

from hashlib import file_digest, sha256
from io import BytesIO
import tracemalloc

from docx import Document
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_entry_upload as entry


class ChunkedUpload(BytesIO):
    """A Streamlit-like upload that refuses whole-file materialization."""

    def __init__(self, data):
        super().__init__(data)
        self.name = "synthetic-starting-report.docx"
        self.size = len(data)
        self.largest_read = 0

    def getvalue(self):
        raise AssertionError("The Starting Report picker requested the whole upload.")

    def read(self, size=-1):
        assert 0 < size <= 1024 * 1024
        self.largest_read = max(self.largest_read, size)
        return super().read(size)


def _source(text):
    document = Document()
    document.add_heading("Synthetic Monthly Report", 0)
    document.add_heading("Activity Summary", 1)
    document.add_paragraph(text)
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def test_first_picker_streams_and_preserves_replacement_and_retry(monkeypatch, tmp_path):
    first, second = _source("Synthetic September activity."), _source("Synthetic October activity.")
    selected = {"upload": ChunkedUpload(first)}
    calls = []
    real_stage = entry._stage

    def stage(upload):
        calls.append(upload)
        return real_stage(upload)

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(entry.st, "file_uploader", lambda *args, **kwargs: selected["upload"])
    monkeypatch.setattr(entry, "inferred_contracts", lambda inspection, contracts: ("Synthetic",))
    monkeypatch.setattr(entry, "_stage", stage)
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_entry_upload import render_first_upload
upload, stage, contracts = render_first_upload(lambda key, value: key, ("Synthetic",))
st.session_state["result"] = (stage[2].sha256 if stage else "", contracts)
''', default_timeout=30).run()
    assert not app.exception
    assert app.session_state["result"] == (sha256(first).hexdigest(), ("Synthetic",))
    prior = app.session_state[entry.ENTRY_STAGE]
    app.run()
    assert len(calls) == 1

    selected["upload"] = ChunkedUpload(b"not a synthetic docx")
    app.run()
    assert not app.exception
    assert app.session_state["result"] == ("", ())
    assert app.session_state[entry.ENTRY_STAGE][1] == prior[1]
    assert prior[1].exists()
    app.run()
    assert len(calls) == 2
    next(button for button in app.button if button.label == "Retry report analysis").click().run()
    assert len(calls) == 3 and prior[1].exists()

    selected["upload"] = ChunkedUpload(second)
    app.run()
    assert not app.exception
    assert app.session_state["result"] == (sha256(second).hexdigest(), ("Synthetic",))
    assert len(calls) == 4 and not prior[1].exists()
    assert selected["upload"].largest_read <= 1024 * 1024


@pytest.mark.parametrize("size,accepted", [(1023, True), (1024, True), (1025, False)])
def test_digest_enforces_actual_size_when_metadata_understates_it(monkeypatch, size, accepted):
    monkeypatch.setattr(entry, "MAX_DOCX_BYTES", 1024)
    raw = b"s" * size
    upload = ChunkedUpload(raw)
    upload.size = 1
    if accepted:
        assert entry._upload_digest(upload) == sha256(raw).hexdigest()
    else:
        with pytest.raises(ValueError, match="limit"):
            entry._upload_digest(upload)
    assert upload.tell() == 0


def test_changed_upload_is_not_published_over_a_previous_review(monkeypatch, tmp_path):
    first = _source("Synthetic first source.")
    second = _source("Synthetic second source.")
    replaced = _source("Synthetic replacement source.")
    selected = {"upload": ChunkedUpload(first), "swap": False}
    real_stage = entry._stage

    def stage(upload):
        if selected["swap"]:
            upload.seek(0)
            upload.truncate()
            upload.write(replaced)
            upload.seek(0)
        return real_stage(upload)

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(entry.st, "file_uploader", lambda *args, **kwargs: selected["upload"])
    monkeypatch.setattr(entry, "inferred_contracts", lambda inspection, contracts: ("Synthetic",))
    monkeypatch.setattr(entry, "_stage", stage)
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_entry_upload import render_first_upload
upload, stage, contracts = render_first_upload(lambda key, value: key, ("Synthetic",))
st.session_state["result"] = (stage[2].sha256 if stage else "", contracts)
''', default_timeout=30).run()
    assert not app.exception
    prior = app.session_state[entry.ENTRY_STAGE]
    selected.update(upload=ChunkedUpload(second), swap=True)
    app.run()
    assert not app.exception
    assert app.session_state["result"] == ("", ())
    assert app.session_state[entry.ENTRY_STAGE][1] == prior[1]
    assert prior[1].exists()
    assert any("changed" in warning.value.lower() for warning in app.warning)


def test_changed_upload_is_not_reanalysed_by_the_next_setup_screen(monkeypatch, tmp_path):
    from app import monthly_report_section_ui as section_ui

    class Upload(BytesIO):
        name = "synthetic.docx"

        def __init__(self, raw):
            super().__init__(raw)
            self.size = len(raw)

    first = _source("Synthetic first source.")
    second = _source("Synthetic second source.")
    replaced = _source("Synthetic replacement source.")
    selected = {"upload": Upload(first), "swap": False}
    real_stage = entry._stage
    extra_stages = []

    def stage(upload):
        if selected["swap"]:
            upload.seek(0)
            upload.truncate()
            upload.write(replaced)
            upload.seek(0)
        return real_stage(upload)

    def section_stage(upload):
        extra_stages.append(upload)
        return real_stage(upload)

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(entry.st, "file_uploader", lambda *args, **kwargs: selected["upload"])
    monkeypatch.setattr(entry, "inferred_contracts", lambda inspection, contracts: ())
    monkeypatch.setattr(entry, "_stage", stage)
    monkeypatch.setattr(section_ui, "_stage", section_stage)
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_entry_upload import render_first_upload
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_model import Facility, ReportPeriod, ReportProfile
from app.monthly_report_ui import _field
profile = ReportProfile("Synthetic", "site-a", "Synthetic Site A", (Facility("a", "Synthetic Site A"),))
upload, stage, _ = render_first_upload(_field, ("Synthetic",))
render_section_setup("Synthetic", ReportPeriod(2026, 10), "Synthetic operator", _field,
                     identity=profile, entry_upload=upload, entry_stage=stage, entry_active=True)
''', default_timeout=30).run()
    assert not app.exception
    prior = app.session_state[entry.ENTRY_STAGE]
    selected.update(upload=Upload(second), swap=True)
    app.run()
    assert not app.exception
    assert prior[1].exists()
    assert app.session_state[entry.ENTRY_STAGE][1] == prior[1]
    assert not extra_stages
    assert any("changed" in warning.value.lower() for warning in app.warning)


def test_85mib_media_report_reaches_the_first_picker_review_without_a_whole_file_read(monkeypatch, tmp_path):
    from scripts.qa_large_starting_report_fixture import write_source

    source = write_source(tmp_path / "synthetic-85mib.docx")
    assert 84 * 1024 * 1024 < source.stat().st_size < 86 * 1024 * 1024

    class DiskUpload:
        name = source.name
        size = source.stat().st_size

        def __init__(self):
            self.stream = source.open("rb")

        def getvalue(self):
            pytest.fail("The first picker must not materialize a second whole upload.")

        def read(self, size=-1):
            assert 0 < size <= 1024 * 1024
            return self.stream.read(size)

        def seek(self, offset, whence=0):
            return self.stream.seek(offset, whence)

    upload = DiskUpload()
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(entry.st, "file_uploader", lambda *args, **kwargs: upload)
    monkeypatch.setattr(entry, "inferred_contracts", lambda inspection, contracts: ("Synthetic",))
    tracemalloc.start()
    try:
        app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_entry_upload import render_first_upload
upload, stage, contracts = render_first_upload(lambda key, value: key, ("Synthetic",))
st.session_state["result"] = (stage[2].sha256 if stage else "", contracts)
''', default_timeout=90).run()
        assert not app.exception
        staged = app.session_state[entry.ENTRY_STAGE]
        assert staged[1].stat().st_size == source.stat().st_size
        assert len([item for item in staged[2].items if item.kind == "image"
                    and item.image_width == 4096 and item.image_height == 2400]) == 3
        with source.open("rb") as stream:
            assert staged[2].sha256 == file_digest(stream, "sha256").hexdigest()
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
        upload.stream.close()
    print(f"Synthetic DOCX: {source.stat().st_size} bytes; traced first-picker peak: {peak} bytes")
    assert peak < 32 * 1024 * 1024
