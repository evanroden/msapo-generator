"""The first Starting Report picker reads uploaded sources in bounded chunks."""

from hashlib import file_digest, sha256
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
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


def test_linux_process_peak_excludes_parent_history_and_counts_child_allocations():
    from scripts.qa_process_memory import linux_peak_rss_kib

    if not sys.platform.startswith("linux"):
        with pytest.raises(RuntimeError, match="Linux"):
            linux_peak_rss_kib()
        return
    script = r'''
import gc, json, resource, subprocess, sys
allocation = bytearray(128 * 1024 * 1024)
del allocation
gc.collect()
parent_peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
child = """from scripts.qa_process_memory import linux_peak_rss_kib
import json
before = linux_peak_rss_kib()
allocation = bytearray(32 * 1024 * 1024)
after = linux_peak_rss_kib()
print(json.dumps([before, after]))
"""
before, after = json.loads(subprocess.check_output([sys.executable, '-c', child], text=True))
assert after - before >= 16 * 1024, (before, after)
assert after + 32 * 1024 < parent_peak, (after, parent_peak)
'''
    result = subprocess.run([sys.executable, "-c", script],
                            cwd=Path(__file__).resolve().parents[1],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def _exercise_85mib_ordinary_flow(tmp_path, peak_limit_kib):
    """Use both ordinary picker screens, then edit and reopen the saved draft."""
    script = r'''
from dataclasses import replace
from hashlib import file_digest
from io import BytesIO
from pathlib import Path
import sys
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from app import monthly_report_entry_upload as entry, monthly_report_library as library
from app.monthly_report_model import ReportPeriod, ResolvedBlock
from scripts.qa_large_starting_report_fixture import write_source

root = Path(sys.argv[1])
source = write_source(root / "synthetic-85mib.docx")
assert 84 * 1024 * 1024 < source.stat().st_size < 86 * 1024 * 1024
upload = BytesIO(source.read_bytes())  # Model Streamlit's already-received upload.
upload.name, upload.size = source.name, source.stat().st_size
real_picker = entry.st.file_uploader
def picker(label, *args, **kwargs):
    return upload if label == "Starting report" else real_picker(label, *args, **kwargs)
with patch.object(entry.st, "file_uploader", picker), patch.object(entry, "inferred_contracts", return_value=()):
    app = AppTest.from_string("""
from app.monthly_report_entry_upload import render_first_upload
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_model import Facility, ReportPeriod, ReportProfile
from app.monthly_report_ui import _field
profile = ReportProfile('Synthetic Contract', 'site-a', 'Synthetic Site A', (Facility('a', 'Synthetic Site A'),))
upload, stage, _ = render_first_upload(_field, ('Synthetic Contract',))
render_section_setup(profile.contract, ReportPeriod(2026, 11), 'Synthetic operator', _field,
                     identity=profile, entry_upload=upload, entry_stage=stage, entry_active=True)
""", default_timeout=120).run()
    assert not app.exception, [x.message for x in app.exception]
    next(x for x in app.button if x.label == 'Confirm source sites').click().run()
    button = next(x for x in app.button if x.label == 'Continue to this month’s updates')
    assert not button.disabled
    button.click().run()
    assert not app.exception, [x.message for x in app.exception]

saved = library.load_imported_draft('Synthetic Contract', 'site-a')
assert saved is not None
assert not any(b.key == 'activity_summary' and b.text for b in saved.blocks)
picture_keys = ('org_chart', 'business_hours_workflow', 'after_hours_workflow')
images = {key: next(b for b in saved.blocks if b.key == key).asset_hashes for key in picture_keys}
assert all(len(value) == 1 for value in images.values())
original = library.imported_original('Synthetic Contract', 'site-a')
with source.open('rb') as first, original.open('rb') as second:
    assert file_digest(first, 'sha256').digest() == file_digest(second, 'sha256').digest()
period = ReportPeriod(2026, 11)
previous = library.load_snapshot('Synthetic Contract', 'site-a', period)
edited = replace(saved, blocks=tuple(b for b in saved.blocks if b.key != 'activity_summary') +
                 (ResolvedBlock('activity_summary', 'This month', text='Synthetic revised activity.'),))
library.save_snapshot(edited, expected_revision=previous.revision if previous else 0,
                      entered_editor='Synthetic operator')
reopened = library.load_snapshot('Synthetic Contract', 'site-a', period).draft
assert next(b for b in reopened.blocks if b.key == 'activity_summary').text == 'Synthetic revised activity.'
assert {key: next(b for b in reopened.blocks if b.key == key).asset_hashes for key in picture_keys} == images
from app.monthly_report_asset_review import approve_all_assets
from app import monthly_report_render_jobs as jobs, pdf_converter
from app.monthly_report_docx import generate_report
from zipfile import ZipFile
omissions = {'issues', 'training'}
renderable = replace(reopened,
    blocks=tuple(approve_all_assets(b) if b.asset_hashes else b for b in reopened.blocks),
    sections=tuple(replace(s, included=False) if s.key in omissions else s for s in reopened.sections),
    omitted_sections=tuple(sorted(omissions)))
pdf_converter.OUTPUT_DIR = root
with patch.object(jobs, 'memory_headroom', return_value=128 * 1024 * 1024), \
     patch.object(jobs, 'convert_to_pdf', side_effect=AssertionError('Office must not start under this budget.')):
    package = generate_report(renderable, acknowledged_fingerprint=renderable.fingerprint,
                              asset_loader=lambda ref: library.read_asset('Synthetic Contract', 'site-a', ref))
word = package.docx
assert package.pdf is None and 'memory' in package.pdf_error.lower()
with ZipFile(BytesIO(word)) as package:
    assert b'Synthetic revised activity.' in package.read('word/document.xml')
    assert len([name for name in package.namelist() if name.startswith('word/media/')]) == 3
if sys.platform.startswith('linux'):
    from scripts.qa_process_memory import linux_peak_rss_kib
    peak = linux_peak_rss_kib()
    print(f'Synthetic DOCX: {source.stat().st_size} bytes; process peak RSS: {peak} KiB')
    assert peak < int(sys.argv[2]), f'Peak RSS {peak} KiB exceeds the isolated budget.'
'''
    environment = {**os.environ, "EPC_DATA_DIR": str(tmp_path / "runtime"),
                   "ANTHROPIC_API_KEY": "test-key-not-used", "SMARTSHEET_API_MODE": "disabled"}
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path), str(peak_limit_kib)],
                            cwd=Path(__file__).resolve().parents[1], env=environment,
                            capture_output=True, text=True, timeout=180)
    print(result.stdout, end="")
    assert result.returncode == 0, result.stdout + result.stderr


def test_85mib_ordinary_starting_report_saves_editable_draft_with_bounded_process_memory(tmp_path):
    _exercise_85mib_ordinary_flow(tmp_path, 450 * 1024)


def test_85mib_native_assembly_keeps_a_bounded_memory_reserve(tmp_path):
    _exercise_85mib_ordinary_flow(tmp_path, 420 * 1024)
