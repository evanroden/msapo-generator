"""Synthetic raw OOXML embedded-package recovery via the ordinary save."""
from dataclasses import asdict, replace
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

from lxml import etree
import pytest
from openpyxl import Workbook
from PIL import Image

from app import monthly_report_library as library
from app import monthly_report_sources as sources
from app.monthly_report_embedded_sources import recover_embedded_sources, _suffix
from app.monthly_report_import import ImportError, ImportMapping, inspect_docx, map_items
from app.monthly_report_start_import import analyze_starting_report
from app.monthly_report_model import ReportPeriod
from app.monthly_report_source_recovery import restore_sources
from app.monthly_report_saved_source_reuse import starting_recovery_messages
from tests.conftest import requires_libreoffice
from tests.test_monthly_report_start_import import PERIOD, report_file, save_start, start_app

_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_O = "urn:schemas-microsoft-com:office:office"
_V = "urn:schemas-microsoft-com:vml"


def workbook_bytes(value):
    workbook = Workbook()
    workbook.active.append(("Equipment", "Reading"))
    workbook.active.append(("Synthetic pump", value))
    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def attach_objects(path, entries, *, preview=False, preview_owner=True, independent_picture=False):
    """Passive raw package relationship and body OLE marker, not CFB."""
    with ZipFile(path) as original:
        parts = {name: original.read(name) for name in original.namelist()}
    body = etree.fromstring(parts["word/document.xml"])
    relations = etree.fromstring(parts["word/_rels/document.xml.rels"])
    content_types = etree.fromstring(parts["[Content_Types].xml"])
    ct = "http://schemas.openxmlformats.org/package/2006/content-types"
    for index, (name, raw, external) in enumerate(entries, 1):
        identity = "rIdSyntheticObject" + str(index)
        attrs = {"Id": identity, "Type": _REL + "/package",
                 "Target": name if external else "embeddings/" + name}
        if external:
            attrs["TargetMode"] = "External"
        etree.SubElement(relations, "{" + _PKG + "}Relationship", **attrs)
        paragraph = etree.Element("{" + _W + "}p")
        body.find("{" + _W + "}body").insert(-1, paragraph)
        run = etree.SubElement(paragraph, "{" + _W + "}r")
        obj = etree.SubElement(run, "{" + _W + "}object")
        marker = etree.SubElement(obj, "{" + _O + "}OLEObject",
                                  {"{" + _REL + "}id": identity, "Type": "Link" if external else "Embed"})
        if preview:
            preview_id = "rIdSyntheticPreview" + str(index)
            preview_name = "embedded-preview-" + str(index) + ".png"
            shape_id = "_x0000_i" + str(1024 + index)
            marker.set("ShapeID", shape_id if preview_owner else "_missing")
            shape = etree.Element("{" + _V + "}shape", id=shape_id, type="#_x0000_t75")
            obj.insert(0, shape)
            if index == 1:
                definition = etree.Element("{" + _V + "}shapetype",
                                           {"id": "_x0000_t75", "{" + _O + "}spt": "75"})
                etree.SubElement(definition, "{" + _V + "}stroke", joinstyle="miter")
                obj.insert(0, definition)
            etree.SubElement(shape, "{" + _V + "}imagedata", {"{" + _REL + "}id": preview_id})
            etree.SubElement(relations, "{" + _PKG + "}Relationship", Id=preview_id,
                             Type=_REL + "/image", Target="media/" + preview_name)
            image = BytesIO()
            Image.new("RGB", (220, 120), "orange").save(image, "PNG")
            member = "word/media/" + preview_name
            parts[member] = image.getvalue()
            etree.SubElement(content_types, "{" + ct + "}Override",
                             PartName="/" + member, ContentType="image/png")
            if independent_picture:
                separate = etree.Element("{" + _W + "}p")
                body.find("{" + _W + "}body").insert(-1, separate)
                pict = etree.SubElement(etree.SubElement(separate, "{" + _W + "}r"), "{" + _W + "}pict")
                picture = etree.SubElement(pict, "{" + _V + "}shape")
                etree.SubElement(picture, "{" + _V + "}imagedata", {"{" + _REL + "}id": preview_id})
        if raw is not None and not external:
            member = "word/embeddings/" + name
            parts[member] = raw
            etree.SubElement(content_types, "{" + ct + "}Override",
                             PartName="/" + member, ContentType="application/octet-stream")
    parts["word/document.xml"] = etree.tostring(body, encoding="UTF-8")
    parts["word/_rels/document.xml.rels"] = etree.tostring(relations, encoding="UTF-8")
    parts["[Content_Types].xml"] = etree.tostring(content_types, encoding="UTF-8")
    with ZipFile(path, "w") as archive:
        for name, raw in parts.items():
            archive.writestr(name, raw)


@pytest.mark.parametrize("preview", (False, True))
def test_ordinary_starting_save_recovers_workbook_as_normal_source(monkeypatch, tmp_path, preview):
    path = report_file(tmp_path, activity=("Do not publish this reference sentence.",))
    raw = workbook_bytes(34)
    attach_objects(path, (("misleading.bin", raw, False),), preview=preview)
    inspection = inspect_docx(path)
    item, = (item for item in inspection.items if item.kind == "source_attachment")
    assert not any("embedded-preview-" in pic.image_part for pic in inspection.items)
    with pytest.raises(ImportError, match="source-file review"):
        map_items(path, inspection, (ImportMapping(item.id, "activity_summary"),))
    app = start_app(monkeypatch, tmp_path, path)
    proceed = next(w for w in app.button if w.label == "Continue to this month’s updates")
    assert not proceed.disabled
    imported = save_start(app)
    assert app.session_state["report_resume_import"] == (imported.profile.contract, imported.profile.key, PERIOD.key)
    assert imported.profile.facilities[0].key == "north"
    assert len(imported.sources) == 1
    recovered = imported.sources[0]
    assert recovered.sha256 == sha256(raw).hexdigest()
    assert recovered.suffix == ".xlsx"
    direct, _ = sources.ingest(imported.profile, "misleading.xlsx", raw)
    assert recovered == direct.source
    assert not any("Do not publish" in block.text for block in imported.blocks)
    reopened = library.load_imported_draft(imported.profile.contract, imported.profile.key)
    assert reopened.sources == imported.sources
    assert any("recovered for ordinary" in message for message in starting_recovery_messages(reopened))
    assert starting_recovery_messages(replace(reopened, period=ReportPeriod(2026, 10))) == ()
    library.save_snapshot(reopened, expected_revision=0, entered_editor="Synthetic Editor")
    reopened = library.load_snapshot(reopened.profile.contract, reopened.profile.key, PERIOD).draft
    assert reopened.sources == imported.sources
    available, missing = restore_sources(reopened.profile, reopened.sources)
    assert not missing and len(available) == 1
    assert sources.source_bytes(reopened.profile, available[0].source) == raw


def test_recovery_scope_duplicate_missing_unsupported_and_flattened(monkeypatch, tmp_path):
    path = report_file(tmp_path, table=True, photo=True)
    duplicate, new = workbook_bytes(12), workbook_bytes(34)
    attach_objects(path, (("duplicate.xlsx", duplicate, False), ("misleading.bin", new, False),
                          ("missing.xlsx", None, False),
                          ("legacy.bin", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", False),
                          ("https://example.invalid/never-fetch.xlsx", None, True)))
    other = tmp_path / "other"
    other.mkdir()
    initial = save_start(start_app(monkeypatch, tmp_path, report_file(other)))
    original, _ = sources.ingest(initial.profile, "misleading.xlsx", duplicate)
    reviewed = replace(original.source, classification="Vendor service",
                       captions=((1, "Existing review"),))
    initial = replace(initial, sources=(reviewed,))
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, initial.profile, PERIOD)
    review = {"period": PERIOD.key, "inferred_source": asdict(analysis)}
    assert _suffix(new) == ".xlsx"
    assert _suffix(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1") == ""
    wrong_month = replace(initial, period=ReportPeriod(2026, 10))
    assert recover_embedded_sources(wrong_month, path, review) == (wrong_month, ())
    foreign = dict(review, inferred_source=dict(review["inferred_source"], site_relation="other"))
    assert recover_embedded_sources(initial, path, foreign) == (initial, ())
    result, notes = recover_embedded_sources(initial, path, review)
    assert len(result.sources) == 2
    assert result.sources[0] == reviewed
    assert result.sources[0].filename == result.sources[1].filename == "misleading.xlsx"
    assert result.sources[1].captions != reviewed.captions
    assert {s.sha256 for s in result.sources} == {sha256(duplicate).hexdigest(), sha256(new).hexdigest()}
    assert any("unavailable" in note for note in notes)
    assert any("unsupported" in note for note in notes)
    assert any("linked" in note for note in notes)
    assert any("Rendered pictures and tables" in note for note in notes)
    replay, _ = recover_embedded_sources(result, path, review)
    assert replay.sources == result.sources
    assert {sources.source_bytes(result.profile, source) for source in result.sources} == {duplicate, new}

def test_pdf_and_interrupted_sibling_recovery(monkeypatch, tmp_path):
    import pymupdf
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((50, 50), "Synthetic September 2026 equipment service. " * 3)
    raw_pdf = pdf.tobytes()
    pdf.close()
    raw_book = workbook_bytes(56)
    path = report_file(tmp_path)
    attach_objects(path, (("book.bin", raw_book, False), ("report.bin", raw_pdf, False)))
    other = tmp_path / "other"
    other.mkdir()
    initial = save_start(start_app(monkeypatch, tmp_path, report_file(other)))
    analysis = analyze_starting_report(inspect_docx(path), initial.profile, PERIOD)
    review = {"period": PERIOD.key, "inferred_source": asdict(analysis)}
    assert _suffix(raw_pdf) == ".pdf"
    normal = sources.ingest_batch
    def refuse_first(profile, files, existing):
        if files[0][0] == "book.xlsx":
            raise OSError("synthetic interrupted storage")
        return normal(profile, files, existing)
    monkeypatch.setattr(sources, "ingest_batch", refuse_first)
    partial, notes = recover_embedded_sources(initial, path, review)
    assert tuple(item.suffix for item in partial.sources) == (".pdf",)
    assert any("source intake was unavailable" in note for note in notes)
    monkeypatch.setattr(sources, "ingest_batch", normal)
    finished, _ = recover_embedded_sources(partial, path, review)
    assert {item.suffix for item in finished.sources} == {".xlsx", ".pdf"}
    assert len(finished.sources) == 2
    assert {sources.source_bytes(finished.profile, item) for item in finished.sources} == {raw_pdf, raw_book}


def test_only_standalone_supported_package_avoids_the_artwork_gate(tmp_path):
    path = report_file(tmp_path)
    raw = workbook_bytes(7)
    attach_objects(path, (("book.bin", raw, False),
                          ("wrapped.bin", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", False),
                          ("https://example.invalid/book.xlsx", None, True)))
    # A paragraph mixing independent visible content and an attachment still
    # belongs to its existing artwork review; it is not silently exempted.
    with ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    root = etree.fromstring(parts["word/document.xml"])
    first = next(node for node in root.iter(f"{{{_W}}}object"))
    sibling = etree.SubElement(first.getparent(), f"{{{_W}}}t")
    sibling.text = "Keep this visible caption."
    parts["word/document.xml"] = etree.tostring(root)
    with ZipFile(path, "w") as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    items = inspect_docx(path).items
    assert not any(item.kind == "source_attachment" for item in items)
    assert sum(item.kind == "unsupported" and item.position > 0 for item in items) == 3


@pytest.mark.parametrize("matches", (False, True))
def test_preview_exemption_is_occurrence_scoped(tmp_path, matches):
    path = report_file(tmp_path)
    attach_objects(path, (("book.xlsx", workbook_bytes(7), False),),
                   preview=True, preview_owner=matches, independent_picture=True)
    items = inspect_docx(path).items
    assert sum(item.kind == "source_attachment" for item in items) == int(matches)
    pictures = [item for item in items if item.kind == "image" and "embedded-preview-" in item.image_part]
    # An independently placed image survives even if it uses the same package bytes.
    assert len(pictures) == (1 if matches else 2)
    if not matches:
        assert any(item.kind == "unsupported" and item.position > 0 for item in items)


@pytest.mark.parametrize("pdf_required", (False, pytest.param(True, marks=requires_libreoffice)),
                         ids=("word", "word-and-pdf"))
def test_reference_with_attachment_uses_verified_export_template(monkeypatch, tmp_path, pdf_required):
    from app import monthly_report_designs as designs
    from app.monthly_report_docx import generate_report
    from app.monthly_report_model import ResolvedBlock
    from tests.test_monthly_report_designs import master_reference

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    designs.install_master(master_reference(tmp_path), actor="Synthetic Editor", expected_revision=0)
    reference = report_file(tmp_path, activity=("Never publish this reference sentence.",))
    raw = workbook_bytes(18)
    attach_objects(reference, (("monthly-evidence.xlsx", raw, False),), preview=True)
    original = reference.read_bytes()
    app = start_app(monkeypatch, tmp_path, reference)
    next(b for b in app.button if b.label == "Use ENFRA template and keep this review").click().run()
    assert not app.exception and not app.error
    saved = save_start(app)
    assert designs.is_master(saved.profile)
    assert reference.read_bytes() == original
    stored = library._profile_path(saved.profile.contract, saved.profile.key) / "imports" / (saved.profile.imported_from + ".docx")
    assert stored.read_bytes() == original
    reopened = library.load_imported_draft(saved.profile.contract, saved.profile.key)
    source, = reopened.sources
    assert sources.source_bytes(reopened.profile, source) == raw

    # Supply independent current facts; this intentionally tests output content
    # and artifact isolation, not full-report layout or workbook extraction.
    activity = next(section for section in reopened.sections if section.key == "activity")
    spec = next(block for block in activity.blocks if block.key == "activity_summary")
    draft = replace(reopened, sections=(replace(activity, blocks=(spec,)),),
                    blocks=(ResolvedBlock(spec.key, "This month", text="Independent monthly service completed."),))
    if not pdf_required:
        monkeypatch.setattr("app.monthly_report_docx._convert_report_pdf", lambda draft, data: (None, ""))
    output = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert output.docx
    with ZipFile(BytesIO(output.docx)) as package:
        assert not any(name.startswith("word/embeddings/") or "embedded-preview-" in name
                       for name in package.namelist())
        body = package.read("word/document.xml")
        assert b"Independent monthly service completed." in body
        assert b"Never publish this reference sentence." not in body
    if pdf_required:
        assert output.pdf, output.pdf_error
        import pymupdf
        with pymupdf.open(stream=output.pdf, filetype="pdf") as pdf:
            rendered = "\n".join(page.get_text() for page in pdf)
            assert "Independent monthly service completed." in rendered
            assert "Never publish this reference sentence." not in rendered
            assert not any(page.get_images() for page in pdf)
