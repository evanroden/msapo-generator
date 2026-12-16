"""B04: independent recovery of multiple rejected managed-upload originals.

Actual malformed bytes; AppTest supplies the chooser values, not a browser.
No external reader, production storage, or synthetic parser exception.
"""
from hashlib import file_digest, sha256
from io import BytesIO

from streamlit.testing.v1 import AppTest

from app import monthly_report_ai as ai
from app import monthly_report_sources as sources
from app import monthly_report_upload_ui as ui
from app import receipt_jobs
from app.monthly_report_model import ResolvedBlock, synthetic_profiles
from app.monthly_report_streamed_upload import StagedUpload
from test_monthly_report_malformed_batch_conservation_a86 import _valid_pdf, _valid_png
from test_monthly_report_parser_failure_integrity import oversized_png_header
from test_monthly_source_intake_recovery import APP


def test_multiple_real_failures_retry_independently_then_replace_same_names(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(ai, "configured", lambda: False)

    def no_reader(*args, **kwargs):
        raise AssertionError("Local source recovery must not start an external reader")

    monkeypatch.setattr(receipt_jobs, "start_receipt", no_reader)
    monkeypatch.setattr(ai, "reserve_call", no_reader)
    profile = synthetic_profiles()[0]
    first = ("water-first.txt", b"Water treatment first synthetic note.")
    last = ("water-last.txt", b"Water treatment last synthetic note.")
    bad_pdf = ("damaged.pdf", b"%PDF-1.7\ninvalid body")
    bad_png = ("damaged.png", oversized_png_header())
    selection = [first, bad_pdf, bad_png, last]

    def upload(label, *args, **kwargs):
        if label != "Add source files":
            return None
        streams = []
        for name, raw in selection:
            stream = BytesIO(raw)
            stream.name = name
            streams.append(stream)
        return streams

    monkeypatch.setattr(ui.st, "file_uploader", upload)
    original_ingest = sources.ingest
    attempts = []

    def record_ingest(profile_, name, raw, **kwargs):
        if isinstance(raw, StagedUpload):
            with raw.path.open("rb") as stream:
                digest = file_digest(stream, "sha256").hexdigest()
            assert digest == raw.sha256
        else:
            digest = sha256(raw).hexdigest()
        attempts.append((name, digest))
        return original_ingest(profile_, name, raw, **kwargs)

    monkeypatch.setattr(sources, "ingest", record_ingest)
    app = AppTest.from_string(APP, default_timeout=45).run()
    manual = ResolvedBlock("equipment_issues", "Synthetic issue",
                           text="Unrelated manual finding stays exact.")
    good = [first, last]

    def assert_state(accepted, rejected):
        assert not app.exception
        records = app.session_state["sources"]
        assert {record.id for record in records} == {
            sha256(raw).hexdigest() for _, raw in accepted
        }
        assert len(records) == len(accepted)
        by_name = {record.filename: record for record in records}
        for name, raw in accepted:
            assert sources.source_bytes(profile, by_name[name]) == raw
        for name, raw in (bad_pdf, bad_png):
            digest = sha256(raw).hexdigest()
            assert not sources._path(profile, digest, "." + name.rsplit(".", 1)[1]).exists()
            assert not sources._path(profile, digest, ".json").exists()
        labels = [button.label for button in app.button
                  if button.label.startswith("Retry failed file")]
        assert sorted(labels) == sorted("Retry failed file · " + name for name, _ in rejected)
        notices = "\n".join(item.value for item in (*app.warning, *app.error, *app.info))
        for name, _ in rejected:
            assert "Not read: " + name in notices
        if bad_png in rejected:
            assert "too large to decode safely" in notices
        if bad_pdf in rejected:
            assert "PDF" in notices
        assert "Storage or file reader was unavailable" not in notices

    assert_state(good, [bad_pdf, bad_png])
    assert attempts == [(name, sha256(raw).hexdigest()) for name, raw in selection]
    app.session_state["blocks"]["equipment_issues"] = manual
    app.run()
    assert_state(good, [bad_pdf, bad_png])

    # Retry the second failure first, then the first. After a settled rerun
    # both actions must remain, and neither attempt may replay any sibling.
    for name, raw in (bad_png, bad_pdf):
        before = list(attempts)
        next(button for button in app.button
             if button.label == "Retry failed file · " + name).click().run()
        assert not app.exception
        app.run()
        assert attempts == before + [(name, sha256(raw).hexdigest())]
        assert_state(good, [bad_pdf, bad_png])
        assert app.session_state["blocks"]["equipment_issues"] == manual

    corrected_png = (bad_png[0], _valid_png())
    selection[:] = [first, bad_pdf, corrected_png, last]
    app.run()
    assert_state(good + [corrected_png], [bad_pdf])
    assert app.session_state["blocks"]["equipment_issues"] == manual

    corrected_pdf = (bad_pdf[0], _valid_pdf())
    selection[:] = [first, corrected_pdf, corrected_png, last]
    app.run()
    assert_state(good + [corrected_png, corrected_pdf], [])
    assert app.session_state["blocks"]["equipment_issues"] == manual

    before = list(attempts)
    app.run()
    assert attempts == before
    assert_state(good + [corrected_png, corrected_pdf], [])
    assert app.session_state["blocks"]["equipment_issues"] == manual
