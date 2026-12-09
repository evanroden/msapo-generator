"""Synthetic import capability guidance never changes accepted source content."""
from dataclasses import replace
from io import BytesIO

from docx import Document
from docx.oxml import parse_xml
from PIL import Image
from streamlit.testing.v1 import AppTest

from app import monthly_report_section_ui as ui
from app.monthly_report_import import inspect_docx
from app.monthly_report_sections import section_reviews, build_section_import


def _image(color="navy"):
    raw = BytesIO()
    Image.new("RGB", (480, 320), color).save(raw, "PNG")
    raw.name = "synthetic-picture.png"
    return raw


def _source(tmp_path, *, frame=False):
    doc = Document()
    doc.add_heading("2 Monthly Activity Summary", 1)
    doc.add_paragraph("Synthetic pump inspection completed.")
    table = doc.add_table(rows=2, cols=2)
    for cell, value in zip(table.rows[0].cells, ("Task", "Count")):
        cell.text = value
    for cell, value in zip(table.rows[1].cells, ("Inspections", "3")):
        cell.text = value
    doc.add_picture(_image())
    if frame:
        doc.add_paragraph()._p.append(parse_xml('''
<w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
     xmlns:v="urn:schemas-microsoft-com:vml"><w:pict>
<v:shape id="synthetic-frame" style="width:120pt;height:40pt"><v:textbox>
<w:txbxContent><w:p><w:r><w:t>Floating synthetic label</w:t></w:r></w:p></w:txbxContent>
</v:textbox></v:shape></w:pict></w:r>'''))
    path = tmp_path / "synthetic-content-types.docx"
    doc.save(path)
    inspected = inspect_docx(path)
    section = next(s for s in section_reviews(inspected) if s.key == "activity")
    return path, inspected, section


APP = '''
import streamlit as st
from app.monthly_report_section_ui import _section_card
from app.monthly_report_ui import _field
from app.monthly_report_model import ReportPeriod
plans = st.session_state.setdefault("plans", {})
_section_card(st.session_state["section"], st.session_state["path"],
              st.session_state["inspection"], ReportPeriod(2026, 9),
              "content_type", _field, plans, True)
'''


def _app(tmp_path, monkeypatch, *, frame=False):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    path, inspection, section = _source(tmp_path, frame=frame)
    app = AppTest.from_string(APP, default_timeout=30)
    app.session_state["path"] = path
    app.session_state["inspection"] = inspection
    app.session_state["section"] = section
    app.run()
    assert not app.exception
    return app, path, inspection, section


def test_real_word_section_distinguishes_editable_table_from_image(tmp_path, monkeypatch):
    app, path, inspection, section = _app(tmp_path, monkeypatch)
    original = path.read_bytes()
    summary = [c.value for c in app.caption if c.value.startswith("Imported content:")]
    assert summary == ["Imported content: 1 text item · 1 native table · 1 picture"]
    assert any("not editable" in c.value and "Leave out" in c.value for c in app.caption)
    # The shared pre-review entry point runs before the native table/picture controls.
    flattened = list(app)
    summary_index = next(n for n, e in enumerate(flattened)
                         if e.type == "caption" and e.value == summary[0])
    assert summary_index < next(n for n, e in enumerate(flattened) if e.type == "dataframe")
    assert len(app.dataframe) == 1
    # The picture is monthly work: it is shown for reference with no
    # populate choice, unlike the editable table preview above.
    assert not any(r.label == "Use this picture" for r in app.radio)
    assert any("Monthly picture" in c.value for c in app.caption)
    plan = app.session_state["plans"]["activity"]
    assert plan["approved"]
    before = {key: plan[key] for key in ("selected", "texts", "tables", "picture_roles")}
    app.run()
    assert not app.exception
    assert {key: app.session_state["plans"]["activity"][key] for key in before} == before
    assert path.read_bytes() == original
    assert inspect_docx(path) == inspection


def test_floating_frame_text_is_not_advertised_as_editable(tmp_path, monkeypatch):
    app, path, inspection, section = _app(tmp_path, monkeypatch, frame=True)
    assert any(item.kind == "unsupported" for item in section.items)
    summary = next(c.value for c in app.caption if c.value.startswith("Imported content:"))
    assert "1 text item" in summary and "2 text items" not in summary
    assert "1 layout needing review" in summary
    assert any("extracted labels" in c.value for c in app.caption)
    # The frame is monthly layout that starts fresh: it is never advertised
    # as editable text and never populates the new report.
    assert app.session_state["plans"]["activity"]["approved"]
    assert any("start fresh" in c.value for c in app.caption)
    mapped, _ = build_section_import(path, inspection, (app.session_state["plans"]["activity"],))
    assert not any("Floating synthetic label" in b.text for b in mapped.blocks)
    assert not any(b.key == "activity_summary" for b in mapped.blocks)


def test_picture_has_source_purpose_in_native_caption(tmp_path, monkeypatch):
    app, _, _, section = _app(tmp_path, monkeypatch)
    def captions():
        return [image.caption for element in app.get("image") for image in element.proto.imgs]
    assert "Picture 1 · Imported picture in Monthly Activity Summary · Image-only" in captions()
    # Existing extracted caption text can provide a more specific purpose; the
    # UI must not run OCR or invent one when this metadata is absent.
    app.session_state["section"] = replace(section, items=tuple(
        replace(i, text="Synthetic pump inspection chart") if i.kind == "image" else i
        for i in section.items))
    app.run()
    assert not app.exception
    assert "Picture 1 · Synthetic pump inspection chart · Image-only" in captions()


def test_replacement_keeps_adjacent_editable_text_and_table(tmp_path, monkeypatch):
    app, path, inspection, section = _app(tmp_path, monkeypatch)
    original = path.read_bytes()
    picture = next(i for i in section.items if i.kind == "image")
    # Monthly pictures offer no populate or replacement choice; the
    # adjacent text/table payloads stay recorded for reference and the
    # section approves without populating anything.
    assert not any(r.label == "Use this picture" for r in app.radio)
    plan = app.session_state["plans"]["activity"]
    assert picture.id not in plan["selected"]
    assert picture.id in plan["monthly_not_carried"]
    assert plan["approved"]
    old_text, old_tables = dict(plan["texts"]), dict(plan["tables"])
    text_item = next(i for i in section.items if i.kind == "text")
    table_item = next(i for i in section.items if i.kind == "table")
    assert text_item.id in plan["monthly_not_carried"]
    assert table_item.id in plan["monthly_not_carried"]
    mapped, _ = build_section_import(path, inspection, (plan,))
    assert not any(b.key in ("activity_summary", "improvements", "work_orders") for b in mapped.blocks)
    assert not any(b.asset_hashes for b in mapped.blocks)
    app.run()
    assert not app.exception
    assert app.session_state["plans"]["activity"]["texts"] == old_text
    assert app.session_state["plans"]["activity"]["tables"] == old_tables
    assert path.read_bytes() == original


def test_inventory_uses_source_location_and_ignores_unused_package_art():
    from app.monthly_report_import import ImportItem
    from app.monthly_report_sections import ImportSection
    from app.monthly_report_content_kind import section_content_description
    content_type_summary = lambda section: section_content_description(section.items, section_key=section.key)

    items = (
        ImportItem("text", "text", "word/document.xml", 1, 1, text="Editable"),
        ImportItem("table", "table", "word/document.xml", 2, 1),
        ImportItem("unresolved", "unsupported", "word/document.xml", 2, 1),
        ImportItem("duplicate-drawing", "unsupported", "word/document.xml", 2, 1),
        # Same position in a different part is not part of the blocked table.
        ImportItem("footer", "text", "word/footer1.xml", 2, 1, text="Footer"),
        ImportItem("unused-image", "image", "word/media/image1.png", 0, 0),
        ImportItem("unused-object", "unsupported", "word/embeddings/object1.bin", 0, 0),
        ImportItem("native-design", "native_layout", "word/document.xml", 3, 1),
    )
    section = ImportSection("activity", "Activity", items)
    assert content_type_summary(section) == "Imported content: 2 text items · 1 native layout · 1 layout needing review"
    assert section.items is items


def test_cover_only_advertises_its_actual_editable_footer():
    from app.monthly_report_import import ImportItem
    from app.monthly_report_sections import ImportSection
    from app.monthly_report_content_kind import section_content_description
    content_type_summary = lambda section: section_content_description(section.items, section_key=section.key)

    items = (
        ImportItem("old-title", "text", "word/document.xml", 1, 1, text="Old month"),
        ImportItem("old-table", "table", "word/document.xml", 2, 1),
        ImportItem("footer", "text", "word/footer1.xml", 1, 1,
                   suggested_slot="footer_text", text="Address"),
        ImportItem("photo", "image", "word/document.xml", 3, 1),
    )
    # The cover states the next step in plain words, never a count of content types.
    assert content_type_summary(ImportSection("cover", "Cover", items)) == (
        "Next step: confirm the cover photo below, or choose No cover photograph. "
        "Other cover content is not copied. The cover footer text can be edited.")
    assert "Cover 1" not in content_type_summary(ImportSection("cover", "Cover", items))
    assert content_type_summary(ImportSection("cover", "Cover", ())) == "Nothing to choose here. The saved cover is used."
    assert content_type_summary(ImportSection("activity", "Activity", ())) == ""


def test_descriptions_are_bounded_literal_and_never_become_source_content():
    from app.monthly_report_import import ImportItem
    from app.monthly_report_content_kind import image_review_caption, image_replacement_guidance
    from app.monthly_report_ui_text import literal

    authored = "[Synthetic](https://example.invalid)\n<b>chart</b>"
    item = ImportItem("picture", "image", "word/document.xml", 1, 1, text=authored)
    assert image_review_caption(item, 2, "activity") == (
        "Picture 2 · " + literal(" ".join(authored.split())) + " · Image-only")
    assert item.text == authored
    long = replace(item, text="x" * 200)
    assert "x" * 177 + "…" in image_review_caption(long, 1, "activity")
    assert "x" * 178 not in image_review_caption(long, 1, "activity")
    assert "choose a destination" in image_replacement_guidance("other").lower()
    assert "chart or contact page" in image_replacement_guidance("organization")
    assert "OCR" not in image_review_caption(replace(item, text=""), 1, "other")
    branded = replace(item, text="", suggested_slot="brand_logo")
    assert image_review_caption(branded, 1, "cover") == "Picture 1 · ENFRA logo · Image-only"
    unknown = replace(branded, suggested_slot="")
    assert image_review_caption(unknown, 1, "cover") == "Picture 1 · Imported picture in Cover · Image-only"


def test_complete_chart_page_caption_and_decisions_remain_explicit(tmp_path, monkeypatch):
    from app import monthly_report_word_pages_ui as page_ui
    from app.monthly_report_import import DocxInspection, ImportItem
    from app.monthly_report_sections import ImportSection
    from app.monthly_report_word_pages import WordPage

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    raw = _image().getvalue()
    monkeypatch.setattr(page_ui, "preserve_word_pages", lambda *a:
                        (WordPage(1, raw, 480, 320, "Synthetic organization chart", False),))
    items = (ImportItem("frame", "unsupported", "word/document.xml", 1, 1, "organization"),)
    app = AppTest.from_string(APP, default_timeout=30)
    app.session_state["path"] = tmp_path / "unused.docx"
    app.session_state["inspection"] = DocxInspection("synthetic", items, (), (), 1)
    app.session_state["section"] = ImportSection("organization", "Organization", items)
    app.run()
    assert not app.exception
    next(b for b in app.button if b.label == "Show original chart pages").click().run()
    next(c for c in app.checkbox if c.label == "Use complete pages for this section").check().run()
    assert not app.exception
    captions = [i.caption for e in app.get("image") for i in e.proto.imgs]
    assert "Original chart/contact page 1 · Image-only" in captions
    plan = app.session_state["plans"]["organization"]
    assert not plan["approved"]
    assert not plan["preserved_assets"]
    assert next(c for c in app.checkbox if c.label == "Include page 1").value is False
