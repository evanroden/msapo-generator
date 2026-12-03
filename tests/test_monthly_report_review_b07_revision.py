"""Direct Review revision safety through visibility, page navigation and retry.

Synthetic AppTest receipts, not physical browser or native output acceptance.
Only the converter boundary is substituted; PDF tickets and rasters are real.
"""
from dataclasses import replace

import pymupdf as fitz

from app import monthly_report_review_preview_ui as review_ui
from app.monthly_report_preview import ReportPreview
from app.monthly_report_source_view_runtime import preview_fingerprint
from test_monthly_report_review_direct_preview import (
    click_preview, owner, preview_state, setup,
)


def _render(draft):
    with fitz.open() as pdf:
        pdf.new_page().insert_text((72, 72), "Synthetic Review cover")
        pdf.new_page().insert_text((72, 72), draft.prepared_by)
        return ReportPreview(pdf.tobytes(), len(pdf), preview_fingerprint(draft),
                             draft.period.label)


def test_late_revision_result_cannot_replace_current_review_and_retry(monkeypatch, tmp_path):
    app, store = setup(monkeypatch, tmp_path)
    try:
        first = replace(app.session_state["draft"], prepared_by="Synthetic old Review fact")
        app.session_state["draft"] = first
        calls = []
        def renderer(draft, loader, *, ticket_only=False):
            calls.append(draft)
            assert ticket_only
            return _render(draft)
        monkeypatch.setattr(review_ui, "preview_report", renderer)
        app.session_state["review_direct_review_preview_activation"] = preview_fingerprint(first)
        app.run()
        assert not app.exception
        prior = preview_state(app)
        assert prior["fingerprint"] == preview_fingerprint(first)
        old_ticket = prior["ticket"]
        old_rasters = store.pages(owner(app), old_ticket, (0, 1), dpi=120)
        assert len(old_rasters) == 2

        changed = replace(first, prepared_by="Synthetic newer Review fact")
        app.session_state["draft"] = changed
        identity = preview_fingerprint(changed)
        def delayed(draft, loader, *, ticket_only=False):
            calls.append(draft)
            assert ticket_only
            return _render(first)
        monkeypatch.setattr(review_ui, "preview_report", delayed)
        app.session_state["review_direct_review_preview_activation"] = identity
        app.run()
        assert not app.exception
        assert calls == [first, changed]
        assert preview_state(app) == prior
        assert store.stats()["pdf_entries"] == 1
        assert store.pages(owner(app), old_ticket, (0, 1), dpi=120) == old_rasters
        assert any("report changed while" in w.value.lower() for w in app.warning)
        assert not any("Current draft · page" in c.value for c in app.caption)
        assert any("latest changes not shown" in c.value for c in app.caption)
        app.run()
        assert calls == [first, changed]

        monkeypatch.setattr(review_ui, "preview_report", renderer)
        click_preview(app)
        fresh = preview_state(app)
        assert fresh["fingerprint"] == identity and fresh["ticket"] != old_ticket
        assert not store.available(owner(app), old_ticket)
        assert store.stats()["pdf_entries"] == 1
        with fitz.open(store._files[fresh["ticket"].key].path) as pdf:
            assert len(pdf) == 2
            assert "Synthetic newer Review fact" in pdf[1].get_text()
            assert "Synthetic old Review fact" not in pdf[1].get_text()
        next(w for w in app.number_input if w.label == "Draft preview page").set_value(2).run()
        assert not app.exception
        assert any("Current draft · page 2 of 2" in c.value for c in app.caption)
        assert calls == [first, changed, changed]
        assert app.session_state["draft"] == changed

        # A previously populated Review must retire its own ticket when the
        # accepted selection is empty, rather than showing an older report.
        empty = replace(changed, sections=())
        app.session_state["draft"] = empty
        app.run()
        assert not app.exception and not preview_state(app)
        assert not store.available(owner(app), fresh["ticket"])
        assert store.stats()["pdf_entries"] == 0
        assert store.stats()["raster_entries"] == 0
        assert not any("Draft page" in c.value or "Current draft · page" in c.value
                       for c in app.caption)
        assert any("No report sections" in c.value for c in app.caption)
        assert not any(b.label == "Preview current draft" for b in app.button)
        assert app.session_state["draft"] == empty
        assert calls == [first, changed, changed]
    finally:
        store.close()
