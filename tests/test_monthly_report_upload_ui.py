from io import BytesIO

from app import monthly_report_upload_ui as ui
from app.monthly_report_content_policy import page_allowed
from test_monthly_report_sources import pdf_bytes


def app_with_library(monkeypatch, tmp_path):
    from test_monthly_report_ui import monthly
    app = monthly(monkeypatch, tmp_path)
    open_source_manager(app)
    return app, None


def open_source_manager(app):
    opener = next((w for w in app.button if w.label == "Manage source files"), None)
    if opener is not None:
        opener.click().run()
    assert not app.exception
    assert any(w.label == "Add source files" for w in app.get("file_uploader"))
    assert not any(w.label == "Read monthly files" for w in app.button)
    assert any(w.label == "Done with source files" for w in app.button)
    assert not any(w.label == "Add work-order spreadsheets" for w in app.checkbox)


def current_draft(app):
    return next(value for key, value in app.session_state.filtered_state.items()
                if key.startswith("report_guided_") and key.endswith("_draft")
                and hasattr(value, "blocks"))


def cmms_ready(app):
    return any("_cmms_" in key and key.endswith("_result") and value for key, value in app.session_state.filtered_state.items())


def button(app, label):
    return next(w for w in app.button if w.label == label)


def select(app, label):
    return next(w for w in app.selectbox if w.label == label)


def reviewed_source(app):
    return next(value[0].source for key, value in app.session_state.filtered_state.items()
                if key.endswith("_evidence") and isinstance(value, tuple) and value)


def upload(monkeypatch, name, data):
    stream = BytesIO(data)
    stream.name = name
    original = ui.st.file_uploader
    monkeypatch.setattr(ui.st, "file_uploader", lambda label, *args, **kwargs:
                        [stream] if label in ("Monthly source files", "Add source files") else original(label, *args, **kwargs))


def test_one_batch_action_adds_reviewed_pages_once_and_preserves_them_on_neutral_reruns(monkeypatch, tmp_path):
    app, _ = app_with_library(monkeypatch, tmp_path)
    assert not any(w.label == "Add reviewed vendor service pages" for w in app.checkbox)
    upload(monkeypatch, "synthetic.pdf", pdf_bytes(3))
    app.run()
    app.run()  # Upload performs the free native read.
    assert not app.exception
    assert next(w for w in app.multiselect if w.label == "Included pages / extracted items").value == [1, 2, 3]
    select(app, "Classification").set_value("Vendor service").run()
    for page in (1, 2, 3):
        select(app, "Preview page / item").set_value(page).run()
        button(app, "Include page").click().run()
    assert not any(w.label in ("Prepare selected pages", "Add prepared pages and tables to this draft") for w in app.button)
    assert not any(b.key == "improvements" and b.asset_hashes for b in current_draft(app).blocks)
    button(app, "Add selected pages and tables to report").click().run()
    assert not app.exception
    added = next(b for b in current_draft(app).blocks if b.key == "improvements")
    assert len(added.asset_hashes) == len(set(added.asset_hashes)) == 3
    original = current_draft(app).fingerprint
    app.run()
    assert current_draft(app).fingerprint == original
    button(app, "Add selected pages and tables to report").click().run()
    assert not app.exception
    assert current_draft(app).fingerprint == original
    app.segmented_control[0].set_value("Expense reimbursement").run()
    app.segmented_control[0].set_value("Monthly report").run()
    assert not app.exception
    assert next(b for b in current_draft(app).blocks if b.key == "improvements") == added
    assert reviewed_source(app).selected_pages == (1, 2, 3)


def test_changed_caption_cannot_reuse_a_prepared_batch_or_partially_change_report(monkeypatch, tmp_path):
    app, _ = app_with_library(monkeypatch, tmp_path)
    upload(monkeypatch, "synthetic.pdf", pdf_bytes(1))
    app.run()
    app.run()  # Upload performs the free native read.
    select(app, "Classification").set_value("Vendor service").run()
    button(app, "Include page").click().run()
    before = current_draft(app)
    next(w for w in app.text_input if w.label == "Page caption").set_value("Changed review caption").run()
    button(app, "Add selected pages and tables to report").click().run()
    assert not app.exception
    assert any("Check page 1" in w.value for w in app.error)
    assert current_draft(app).blocks == before.blocks
    assert not any(key.endswith("_prepared_pages") for key in app.session_state.filtered_state)
    button(app, "Include page").click().run()
    button(app, "Add selected pages and tables to report").click().run()
    assert not app.exception
    assert next(b for b in current_draft(app).blocks if b.key == "improvements").asset_captions == ("Changed review caption",)


def test_checked_pages_are_added_while_other_pages_still_wait(monkeypatch, tmp_path):
    """One page that is still to be checked held back every checked one (#1780, point 19)."""
    from app.monthly_report_section_uploads import page_identity
    app, _ = app_with_library(monkeypatch, tmp_path)
    upload(monkeypatch, "synthetic.pdf", pdf_bytes(3))
    app.run()
    app.run()  # Upload performs the free native read.
    select(app, "Classification").set_value("Vendor service").run()

    def added():
        block = next(b for b in current_draft(app).blocks if b.key == "improvements")
        return tuple(page_identity(ref)[1] for ref in block.references)

    def waiting():
        return [c.value for c in app.caption if c.value.startswith("Only checked pages are added")]

    # Nothing is checked yet, so there is nothing to add and the press says why.
    assert not waiting()
    button(app, "Add selected pages and tables to report").click().run()
    assert any("Check page 1" in e.value for e in app.error) and not added()
    for number, left in ((1, "2 pages"), (2, "1 page")):
        button(app, "Include page").click().run()
        assert waiting() == [f"Only checked pages are added. Still to check: {left} of synthetic.pdf."]
        button(app, "Add selected pages and tables to report").click().run()
        assert not app.exception and not any("Check page" in e.value for e in app.error)
        assert added() == tuple(range(1, number + 1))
        source, = current_draft(app).sources
        assert source.selected_pages == (1, 2, 3) and [page for page, _ in source.client_page_reviews] == [*range(1, number + 1)]
    button(app, "Include page").click().run()
    assert not waiting()
    button(app, "Add selected pages and tables to report").click().run()
    assert added() == (1, 2, 3) and not app.exception and not any("Check page" in e.value for e in app.error)


def test_cmms_mapping_applies_real_schema_and_invalidates_on_change(monkeypatch, tmp_path):
    app, _ = app_with_library(monkeypatch, tmp_path)
    upload(monkeypatch, "synthetic.csv", b"Work order,Finished,Facility,Type\n001,2026-09-02,Demo North,PM\n")
    app.run()
    app.run()  # Upload performs the free native read.
    assert not app.exception
    assert select(app, "Classification").value == "CMMS export"
    for label, value in (("Finish date column", "Finished"), ("Work-order identity column", "Work order"),
                         ("Facility column", "Facility"), ("PM/CM category column", "Type")):
        select(app, label).set_value(value).run()
    next(w for w in app.multiselect if w.label == "Category values that mean PM").set_value(["PM"]).run()
    assert not any(w.label == "I confirm this CMMS mapping and coverage" for w in app.checkbox)
    button(app, "Use these spreadsheet columns").click().run()
    assert not app.exception
    assert not cmms_ready(app)
    assert any("Choose whether a valid finish date" in w.value for w in app.error)
    next(w for w in app.checkbox if w.label == "A valid finish date means completed work in this export").check().run()
    button(app, "Use these spreadsheet columns").click().run()
    assert not app.exception
    assert cmms_ready(app)
    # The accepted choice survives a neutral rerun, but changing the mapped
    # date column cannot reuse it or leave old mapping results current.
    app.run()
    assert next(w for w in app.checkbox if w.label == "A valid finish date means completed work in this export").value
    select(app, "Finish date column").set_value("").run()
    assert not app.exception
    assert not cmms_ready(app)
    assert not next(w for w in app.checkbox if w.label == "A valid finish date means completed work in this export").value
    button(app, "Use these spreadsheet columns").click().run()
    assert not app.exception
    assert any("Map the finish date and work-order identity" in w.value for w in app.error)
    assert not cmms_ready(app)


def test_guided_page_review_keeps_omits_and_invalidates_caption(monkeypatch, tmp_path):
    app, _ = app_with_library(monkeypatch, tmp_path)
    upload(monkeypatch, "synthetic.pdf", pdf_bytes(3))
    app.run()
    app.run()  # Upload performs the free native read.
    assert not button(app, "Include page").disabled
    assert not any(w.label.startswith("I checked this page:") for w in app.checkbox)
    button(app, "Include page").click().run()
    assert not app.exception
    assert select(app, "Preview page / item").value == 2
    button(app, "Exclude page").click().run()
    assert select(app, "Preview page / item").value == 3
    assert next(w for w in app.multiselect if w.label == "Included pages / extracted items").value == [1, 3]
    button(app, "Include page").click().run()
    assert button(app, "Next page needing review").disabled
    select(app, "Preview page / item").set_value(1).run()
    next(w for w in app.text_input if w.label == "Page caption").set_value("Changed caption").run()
    assert not page_allowed(reviewed_source(app), 1)
    app.segmented_control[0].set_value("Expense reimbursement").run()
    app.segmented_control[0].set_value("Monthly report").run()
    assert not app.exception
    assert next(w for w in app.multiselect if w.label == "Included pages / extracted items").value == [1, 3]
    assert not page_allowed(reviewed_source(app), 1)
    select(app, "Preview page / item").set_value(2).run()
    button(app, "Include page").click().run()
    assert select(app, "Preview page / item").value == 1
    assert next(w for w in app.multiselect if w.label == "Included pages / extracted items").value == [1, 2, 3]


def test_a_priced_pdf_page_can_be_included_by_guided_action(monkeypatch, tmp_path):
    # Its vendor prices are covered wherever the page prints (#1780).
    import pymupdf as fitz
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 50), "Inspected equipment. Invoice amount: $500")
        raw = pdf.tobytes()
    app, _ = app_with_library(monkeypatch, tmp_path)
    upload(monkeypatch, "synthetic-price.pdf", raw)
    app.run()
    app.run()  # Upload performs the free native read.
    assert not app.exception
    assert not button(app, "Include page").disabled
    assert not any(w.label.startswith("I checked this page:") for w in app.checkbox)
    button(app, "Exclude page").click().run()
    assert not app.exception
    assert next(w for w in app.multiselect if w.label == "Included pages / extracted items").value == []


def test_include_action_requires_visible_page_and_price_free_caption(monkeypatch, tmp_path):
    app, _ = app_with_library(monkeypatch, tmp_path)
    upload(monkeypatch, "synthetic.pdf", pdf_bytes(1))
    app.run()
    app.run()  # Upload performs the free native read.
    assert not button(app, "Include page").disabled
    next(w for w in app.text_input if w.label == "Page caption").set_value("Invoice total: $500").run()
    assert button(app, "Include page").disabled
    assert not page_allowed(reviewed_source(app), 1)
    next(w for w in app.text_input if w.label == "Page caption").set_value("Equipment inspection").run()
    def missing_preview(*args, **kwargs):
        raise OSError("Synthetic preview unavailable")
    monkeypatch.setattr(ui.sources, "page_image", missing_preview)
    app.run()
    assert not app.exception and button(app, "Include page").disabled
    assert not page_allowed(reviewed_source(app), 1)
    assert any("Synthetic preview unavailable" in w.value for w in app.error)
