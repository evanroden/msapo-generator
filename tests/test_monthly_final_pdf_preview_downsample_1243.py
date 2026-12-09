"""An oversized finished PDF gets a smaller in-app view, not a refusal (#1243).

The owner's revision (30 Nov) keeps this silent: no "compressed" callout.
Download PDF keeps the exact bytes; only the disposable view is smaller.
"""
import os
from contextlib import contextmanager
from types import SimpleNamespace

import pymupdf as fitz
import pytest

from app import monthly_report_output_ui as output_ui
from app import reference_preview

CAP = 300 * 1024


@pytest.fixture
def rendered(monkeypatch):
    state, previews, captions, info = {}, [], [], []

    @contextmanager
    def container(*, key):
        yield

    monkeypatch.setattr(output_ui.st, "session_state", state)
    monkeypatch.setattr(output_ui.st, "container", container)
    monkeypatch.setattr(output_ui.st, "markdown", lambda *a, **k: None)
    monkeypatch.setattr(output_ui.st, "caption", captions.append)
    monkeypatch.setattr(output_ui.st, "info", info.append)
    monkeypatch.setattr(reference_preview, "render_reference", lambda **kwargs: previews.append(kwargs))
    monkeypatch.setattr(output_ui, "MAX_INLINE_FINAL_PDF_BYTES", CAP)
    return SimpleNamespace(state=state, previews=previews, captions=captions, info=info)


def _large_pdf(pages=3):
    document = fitz.open()
    for _ in range(pages):
        page = document.new_page(width=612, height=792)
        pix = fitz.Pixmap(fitz.csRGB, 500, 500, os.urandom(500 * 500 * 3), False)
        page.insert_image(page.rect, stream=pix.tobytes("png"))
    raw = document.tobytes()
    document.close()
    assert len(raw) > CAP
    return raw


def test_oversized_final_pdf_gets_smaller_view_with_same_pages(rendered):
    raw = _large_pdf()
    current = SimpleNamespace(docx=b"word", pdf=raw, pdf_name="final.pdf", fingerprint="draft-1")
    rendered.state["monthly_package"] = current
    draft = SimpleNamespace(fingerprint="draft-1")

    output_ui.render_current_session_pdf_preview(current, draft, "monthly", session_scope="session-A")

    assert len(rendered.previews) == 1, rendered.info
    shown = rendered.previews[0]["raw"]
    assert shown.startswith(b"%PDF-") and len(shown) <= CAP
    with fitz.open(stream=shown, filetype="pdf") as view, fitz.open(stream=raw, filetype="pdf") as source:
        assert view.page_count == source.page_count
        assert [p.rect for p in view] == [p.rect for p in source]
    assert current.pdf is raw
    words = " ".join(rendered.captions + rendered.info).casefold()
    assert "compress" not in words and "unavailable" not in words

    # A rerun shows the same view without rebuilding it.
    output_ui.render_current_session_pdf_preview(current, draft, "monthly", session_scope="session-A")
    assert rendered.previews[1]["raw"] is shown


def test_reset_drops_the_view_copy(rendered, monkeypatch):
    monkeypatch.setattr(reference_preview, "discard_reference_scope", lambda scope: None)
    rendered.state["monthly_finished_pdf_view_copy"] = ("digest", b"%PDF-view")
    output_ui.discard_current_session_pdf_preview("monthly", "session-A")
    assert "monthly_finished_pdf_view_copy" not in rendered.state
