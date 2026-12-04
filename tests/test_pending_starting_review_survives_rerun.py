"""A pending starting-report review survives a rerun that loses the uploader.

Streamlit discards a file uploader's bytes when a run does not mount it. That
must not cancel the review; only the user's own clear (its change callback)
does. The source upload uses the existing AppTest seam.
"""

from io import BytesIO

from docx import Document

from test_cover_import_task_ui import stage_source


def _pending_second_review(monkeypatch, tmp_path):
    app, source, incoming = stage_source(monkeypatch, tmp_path)
    next(b for b in app.button if b.label == "Continue to this month’s updates").click().run()
    assert not app.exception
    # Only the report's own secondary uploader (an existing report) supplies
    # the second source; the first-use drop zone has its own lifecycle.
    from app import monthly_report_section_ui as section_ui
    seam = section_ui.st.file_uploader
    def secondary_only(label, *args, **kwargs):
        if str(kwargs.get("key", "")).startswith("report_entry"):
            return None
        return seam(label, *args, **kwargs)
    monkeypatch.setattr(section_ui.st, "file_uploader", secondary_only)
    incoming.clear()
    app.run()
    assert not app.exception
    doc = Document(source)
    doc.add_paragraph("Synthetic second source line.")
    second = BytesIO()
    doc.save(second)
    upload = BytesIO(second.getvalue())
    upload.name, upload.size = "second.docx", len(upload.getvalue())
    incoming["Starting report"] = upload
    app.run()
    assert not app.exception
    key = next((k for k in app.session_state.filtered_state if k.endswith("_stage")
                and app.session_state[k]), None)
    assert key, "A second starting report must open a pending review"
    return app, incoming, key


def test_lost_uploader_bytes_keep_the_pending_review(monkeypatch, tmp_path):
    app, incoming, key = _pending_second_review(monkeypatch, tmp_path)
    incoming.clear()
    app.run()
    assert not app.exception
    assert key in app.session_state.filtered_state, "A rerun without the uploader must not drop the review"


def test_user_clearing_the_uploader_still_cancels_the_review(monkeypatch, tmp_path):
    app, incoming, key = _pending_second_review(monkeypatch, tmp_path)
    incoming.clear()
    app.session_state[key.removesuffix("_stage") + "_uploader_user_changed"] = True
    app.run()
    assert not app.exception
    assert key not in app.session_state.filtered_state
