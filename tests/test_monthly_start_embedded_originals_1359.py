"""Synthetic raw OOXML embedded-package recovery via the ordinary save."""
from dataclasses import asdict, replace
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

from lxml import etree
import pytest
from openpyxl import Workbook

from app import monthly_report_library as library
from app import monthly_report_sources as sources
from app.monthly_report_embedded_sources import recover_embedded_sources, _suffix
from app.monthly_report_import import ImportError, ImportMapping, inspect_docx, map_items
from app.monthly_report_start_import import analyze_starting_report
from app.monthly_report_model import ReportPeriod
from app.monthly_report_source_recovery import restore_sources
from app.monthly_report_saved_source_reuse import starting_recovery_messages
from tests.test_monthly_report_start_import import PERIOD, report_file, save_start, start_app

_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_O = "urn:schemas-microsoft-com:office:office"


def workbook_bytes(value):
    workbook = Workbook()
    workbook.active.append(("Equipment", "Reading"))
    workbook.active.append(("Synthetic pump", value))
    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def attach_objects(path, entries):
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
        etree.SubElement(obj, "{" + _O + "}OLEObject",
                         {"{" + _REL + "}id": identity, "Type": "Link" if external else "Embed"})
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


def test_ordinary_starting_save_recovers_workbook_as_normal_source(monkeypatch, tmp_path):
    path = report_file(tmp_path, activity=("Do not publish this reference sentence.",))
    raw = workbook_bytes(34)
    attach_objects(path, (("misleading.bin", raw, False),))
    inspection = inspect_docx(path)
    item, = (item for item in inspection.items if item.kind == "source_attachment")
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
