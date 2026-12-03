"""B08/F09: real synthetic Review and final artifact revision agreement."""
from dataclasses import replace
from io import BytesIO

from docx import Document
import pymupdf as fitz

from app.monthly_report_docx import generate_report
from app.monthly_report_model import BlockSpec, ResolvedBlock, synthetic_draft
from app.monthly_report_source_view_runtime import preview_fingerprint
from tests.conftest import requires_libreoffice
from test_monthly_report_preview import draft
from test_monthly_report_review_direct_preview import (
    click_preview, owner, preview_state, setup,
)


def _ticket_text(store, ticket):
    # Inspect the private server-side file, not a downloadable draft PDF.
    with fitz.open(store._files[ticket.key].path) as pdf:
        return "\n".join(page.get_text() for page in pdf)


@requires_libreoffice
def test_review_navigation_exclusion_and_final_artifacts_use_current_revision(
        monkeypatch, tmp_path):
    base = draft()
    extra = next(s for s in synthetic_draft(base.profile, base.period).sections
                 if s.key == "training")
    extra = replace(extra, included=True,
                    blocks=(BlockSpec("b08_removed_text", "rich_text"),))
    prior_text = "Synthetic obsolete activity evidence."
    current_text = "Synthetic current activity evidence."
    excluded_text = "Synthetic excluded training evidence."
    original = replace(
        base, sections=(*base.sections, extra),
        blocks=(replace(base.blocks[0], text=prior_text),
                ResolvedBlock("b08_removed_text", "This month", text=excluded_text)),
    )
    app, store = setup(monkeypatch, tmp_path, draft=original)
    try:
        # No converter or render substitution: exercise the private Review PDF
        # path with the same synthetic native assembly used by final output.
        click_preview(app)
        old = preview_state(app)
        assert old["fingerprint"] == preview_fingerprint(original)
        old_ticket = old["ticket"]
        old_text = _ticket_text(store, old_ticket)
        assert prior_text in old_text and excluded_text in old_text
        assert "DRAFT - REVIEW ONLY" in old_text
        assert old_ticket.pages > 1
        next(w for w in app.number_input if w.label == "Draft preview page").set_value(
            old_ticket.pages).run()
        assert not app.exception and preview_state(app) == old
        assert any(f"Current draft · page {old_ticket.pages} of {old_ticket.pages}"
                   in c.value for c in app.caption)

        # Exclusion deliberately preserves the raw source block in the draft.
        revised = replace(
            original, sections=(original.sections[0], replace(extra, included=False)),
            blocks=(replace(original.blocks[0], text=current_text), original.blocks[1]),
        )
        app.session_state["draft"] = revised
        app.run()
        assert not app.exception and preview_state(app) == old
        assert any("latest changes not shown" in c.value for c in app.caption)
        assert not any("Current draft · page" in c.value for c in app.caption)
        click_preview(app)
        fresh = preview_state(app)
        assert fresh["fingerprint"] == preview_fingerprint(revised)
        assert fresh["fingerprint"] != old["fingerprint"]
        assert fresh["ticket"] != old_ticket
        assert not store.available(owner(app), old_ticket)
        assert store.stats()["pdf_entries"] == 1
        assert any("Current draft · page 1 of" in c.value for c in app.caption)
        review_text = _ticket_text(store, fresh["ticket"])
        assert current_text in review_text
        assert prior_text not in review_text and excluded_text not in review_text
        assert "DRAFT - REVIEW ONLY" in review_text
        assert store.pages(owner(app), fresh["ticket"], (0,), dpi=120)
        assert app.session_state["draft"] == revised
        assert app.session_state["draft"].blocks[1].text == excluded_text

        # Review is not the final file. Generate the accepted revision again
        # through the real final assembler, then inspect both actual outputs.
        package = generate_report(app.session_state["draft"])
        assert package.fingerprint == revised.fingerprint
        assert package.pdf, package.pdf_error
        word_text = "\n".join(p.text for p in Document(BytesIO(package.docx)).paragraphs)
        with fitz.open(stream=package.pdf, filetype="pdf") as pdf:
            final_text = "\n".join(page.get_text() for page in pdf)
        for text in (word_text, final_text):
            assert current_text in text
            assert prior_text not in text and excluded_text not in text
            assert "DRAFT - REVIEW ONLY" not in text
        assert preview_state(app) == fresh
        assert app.session_state["draft"] == revised
    finally:
        store.close()
