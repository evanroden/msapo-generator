"""Accepted data gets a truthful summary without approving source pages."""
from dataclasses import asdict, replace
from io import BytesIO

from docx import Document
from PIL import Image
import pytest

from app import monthly_report_library as library, monthly_report_sources as sources
from app.monthly_report_cmms import CMMSMapping, map_cmms
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_model import BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, SectionSpec, synthetic_profiles
from app.monthly_report_source_scope import contribution_receipt
from app.monthly_report_source_status import source_manager_status
from app.monthly_report_work_order_csv import work_order_evidence


PERIOD = ReportPeriod(2026, 9)


@pytest.fixture(params=(".csv", ".xlsx"))
def totals(monkeypatch, tmp_path, request):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    raw = b"Work Order,Date,Status,Facility\n001,2026-09-04,Completed,Demo North\n002,2026-09-05,Open,Demo North\n"
    if request.param == ".xlsx":
        import csv
        from openpyxl import Workbook
        book = Workbook()
        for row in csv.reader(raw.decode().splitlines()): book.active.append(row)
        output = BytesIO(); book.save(output); raw = output.getvalue()
    content, _ = sources.ingest(profile, "synthetic-workorders" + request.param, raw)
    report, = work_order_evidence(content, PERIOD, profile)
    initial = ResolvedBlock("activity_summary", "This month", text="Independent human wording.")
    receipt = contribution_receipt(report.reference, profile, PERIOD, initial.key, text=report.text,
                                   source=content.source, prior_block=initial)
    block = replace(initial, text=initial.text + "\n\n" + report.text, references=(report.reference, receipt))
    draft = ReportDraft(profile, PERIOD, "Synthetic editor",
        (SectionSpec("activity", "2", "Monthly Activity", (BlockSpec(block.key, "rich_text"),)),),
        (block,), sources=(content.source,), synthetic=True)
    return draft, content, raw


def status(draft, content):
    result, = source_manager_status(draft, (content,))
    return result


def test_accepted_totals_are_ready_after_reload_without_a_file_date_ritual(totals):
    draft, content, raw = totals
    assert content.source.service_date == "", "Rows carry their accepted dates; the file has no date label."
    value = status(draft, content)
    assert value.resolved and not value.needs_correction and value.reason == ""
    assert value.summary == "Totals accepted · Monthly Activity"
    assert value.pages == 0 and value.destinations == ("activity_summary",)
    restored = library.draft_from_dict(asdict(draft))
    assert status(restored, replace(content, source=restored.sources[0])) == value
    assert sources.source_bytes(draft.profile, content.source) == raw


def test_unknown_reading_notice_remains_actionable_beside_accepted_totals(totals):
    draft, content, _ = totals
    changed = replace(content.source, notices=(*content.source.notices, "An unreadable source element needs correction."))
    value = status(replace(draft, sources=(changed,)), replace(content, source=changed))
    assert value.needs_correction and not value.resolved and "reading notices" in value.reason
    assert "unreadable" in changed.notices[-1]


@pytest.mark.parametrize("change", ["text", "source", "period"])
def test_changed_accepted_task_reopens_only_affected_source(totals, change):
    draft, content, _ = totals
    other, _ = sources.ingest(draft.profile, "synthetic-reference.txt", b"An unused reference.")
    draft = replace(draft, sources=(*draft.sources, other.source))
    if change == "text":
        draft = replace(draft, blocks=(replace(draft.blocks[0], text=draft.blocks[0].text.replace("2 total", "20 total")),))
    elif change == "source":
        content = replace(content, source=replace(content.source, page_texts=("Changed extraction",)))
        draft = replace(draft, sources=(content.source, other.source))
    else:
        draft = replace(draft, period=ReportPeriod(2026, 10))
    affected, unused = source_manager_status(draft, (content, other))
    assert not affected.resolved and affected.needs_correction
    assert "changed totals" in affected.reason
    assert not unused.resolved and not unused.needs_correction and unused.summary == "Not included"


def test_native_text_inclusion_is_never_mislabeled_reviewed(totals):
    draft, _, _ = totals
    content, _ = sources.ingest(draft.profile, "synthetic-notes.txt",
                              b"Facility: Demo North\nService date: 2026-09-04\nCompleted a synthetic inspection.")
    block = replace(draft.blocks[0], text="Completed a synthetic inspection.",
                    references=(sources.source_reference(content.source, 1),))
    current = replace(draft, sources=(content.source,), blocks=(block,))
    value = status(current, content)
    assert not value.resolved and not value.needs_correction and value.reason == ""
    assert value.summary == "Included content · Monthly Activity"
    from app.monthly_report_ai import evidence_fingerprint, reviewed_block
    suggested = replace(block, ai_written=True,
                        ai_evidence_fingerprint=evidence_fingerprint(current.sources, block.references))
    reviewed = reviewed_block(suggested, current.sources)
    accepted = status(replace(current, blocks=(reviewed,)), content)
    assert accepted.resolved and accepted.summary == "Content reviewed · Monthly Activity"
    changed = status(replace(current, blocks=(replace(reviewed, text="Changed wording"),)), content)
    assert changed.needs_correction and "suggested wording" in changed.reason


@pytest.mark.parametrize("classification", ("Utility results", "Reference only", "CMMS export", "Proposal / quote"))
def test_mixed_docx_keeps_page_review_separate_from_accepted_tables(monkeypatch, tmp_path, classification):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    document = Document()
    document.add_paragraph("Facility: Demo North\nService date: 2026-09-04\nUtility results")
    table = document.add_table(rows=2, cols=4)
    for row, values in zip(table.rows, (("ID", "Finished", "Facility", "Task"),
                                      ("001", "2026-09-04", "Demo North", "Synthetic inspection"))):
        for cell, value in zip(row.cells, values): cell.text = value
    image = BytesIO(); Image.new("RGB", (40, 30), "blue").save(image, "PNG"); image.seek(0)
    document.add_picture(image)
    original = BytesIO(); document.save(original)
    content, _ = sources.ingest(profile, "synthetic-utility-report.docx", original.getvalue())
    assert content.source.facility == "Demo North" and content.source.service_date == "2026-09-04"
    numbers = sources.image_numbers(content)
    assert numbers and len(content.source.page_texts) > len(numbers)
    source = replace(content.source, classification=classification,
                     selected_pages=tuple(range(1, len(content.source.page_texts) + 1)))
    content = replace(content, source=source)
    # DOCX intake retains the table as a native item rather than an XLSX
    # worksheet. Read that unchanged table for this mapping-model check; this
    # does not claim the DOCX uploader exposes a CMMS worksheet control.
    native_table = Document(BytesIO(original.getvalue())).tables[0]
    rows = tuple(tuple(cell.text for cell in row.cells) for row in native_table.rows)
    extracted = sources.SourceTable("Native source table", rows[0], rows[1:])
    mapped = map_cmms(extracted, CMMSMapping("Finished", "ID", facility="Facility", description="Task",
        finish_date_means_completed=True), profile, PERIOD, sources.source_reference(source, 2), scope_source=source)
    sections = (SectionSpec("maintenance", "5", "Onsite service calls", mapped.specs),
                SectionSpec("scorecards", "3", "Scorecards", (BlockSpec("utility_analysis", "image_page"),)))
    draft = ReportDraft(profile, PERIOD, "Synthetic editor", sections, mapped.blocks,
                        sources=(source,), synthetic=True)
    initial = status(draft, content)
    assert not initial.resolved
    assert "Tables accepted" in initial.summary
    if classification == "Utility results":
        assert initial.needs_correction
        assert initial.reason == "Review the selected page and its caption."
    reviewed_source = replace(source, client_page_reviews=tuple((n, page_fingerprint(source, n)) for n in numbers))
    reviewed = replace(content, source=reviewed_source)
    pages, = sources.prepare_pages(profile, (reviewed,), ((source.id, "utility_analysis"),))
    accepted = replace(draft, sources=(reviewed_source,), blocks=(*mapped.blocks, pages))
    complete = status(accepted, reviewed)
    if classification != "Utility results":
        # A current, accepted table and reviewed image bytes do not establish
        # a page use for a reference, spreadsheet or proposal classification.
        assert not complete.resolved
        assert complete.reason == "Review this file's use in the report."
        assert "Tables accepted" in complete.summary and complete.pages == len(numbers)
        assert sources.source_bytes(profile, reviewed_source) == original.getvalue()
        return
    assert complete.resolved and not complete.needs_correction
    assert complete.reason == ""
    assert "Tables accepted" in complete.summary
    assert complete.pages == len(numbers)
    changed = replace(reviewed_source, captions=((numbers[0], "New caption"),))
    stale = status(replace(accepted, sources=(changed,)), replace(reviewed, source=changed))
    assert not stale.resolved and stale.needs_correction
    assert "Tables accepted" in stale.summary
    assert sources.source_bytes(profile, reviewed_source) == original.getvalue()


def test_retained_native_docx_drawing_notice_never_gates_review(monkeypatch, tmp_path):
    from docx.oxml import parse_xml
    from app.monthly_report_import import inspect_docx
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    document = Document()
    document.add_paragraph("Facility: Demo North\nService date: 2026-09-04\nSynthetic native drawing")
    paragraph = document.add_paragraph()
    paragraph._p.append(parse_xml('''<w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        xmlns:v="urn:schemas-microsoft-com:vml"><w:pict><v:group><v:shape id="synthetic-shape">
        <v:textbox><w:txbxContent><w:p><w:r><w:t>Synthetic native artwork</w:t></w:r></w:p></w:txbxContent>
        </v:textbox></v:shape></v:group></w:pict></w:r>'''))
    original = BytesIO(); document.save(original)
    content, _ = sources.ingest(profile, "synthetic-native-drawing.docx", original.getvalue())
    inspection = inspect_docx(sources._path(profile, content.source.sha256, content.source.suffix))
    assert any(item.kind == "unsupported" and "Native Word drawing" in item.note for item in inspection.items)
    block = ResolvedBlock("activity_summary", "This month", text="Synthetic native drawing",
        references=(sources.source_reference(content.source, 1),))
    draft = ReportDraft(profile, PERIOD, "Synthetic editor",
        (SectionSpec("activity", "2", "Monthly Activity", (BlockSpec(block.key, "rich_text"),)),),
        (block,), sources=(content.source,), synthetic=True)
    # The retained-artwork notice stays on the source record but never gates
    # Continue; the drawing's text is extracted and its artwork is retained.
    value = status(draft, content)
    assert value.reason != "Resolve the source reading notices."
    assert not value.needs_correction
    assert any(notice.startswith("Item ") and "Native Word drawing" in notice for notice in content.source.notices)
    from app.monthly_report_source_readiness import gating_reading_notices, unresolved_reading_notices
    # A genuinely unreadable item still gates, with or without re-inspection.
    unreadable = replace(content.source, notices=("Item 9: This original item could not be read.",))
    assert unresolved_reading_notices(unreadable) == ("Item 9: This original item could not be read.",)
    assert gating_reading_notices(profile, unreadable) == ("Item 9: This original item could not be read.",)
    legacy_notice = "DOCX selections are extracted items, not Word page numbers. Native vector objects remain in the original for review."
    assert unresolved_reading_notices(replace(content.source, notices=(legacy_notice,))) == (legacy_notice,)
    assert sources.source_bytes(profile, content.source) == original.getvalue()


def test_retained_item_notices_and_instructional_notices_never_gate(monkeypatch, tmp_path):
    from app.monthly_report_source_readiness import unresolved_reading_notices
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = sources.ingest(profile, "synthetic-notes.txt",
                              b"Facility: Demo North\nService date: 2026-09-04\nSynthetic note.")
    retained = tuple(f"Item {number}: {note}" for number, note in enumerate((
        "Native divider artwork",
        "Unplaced package asset; confirm whether it belongs in this report.",
        "Unlabelled VML artwork: source shape is retained for layout review, not treated as empty text.",
        "Native Word drawing: preserve and review its complete page layout, or add a replacement picture. Nothing is executed during inspection.",
        "Alternate Word representations contain different or unsupported content. Review and replace this exact drawing; every original representation is retained. Cover body element 2 (Word section 1) contains 1 DrawingML shape/group. The modern and fallback Word representations disagree.",
    ), 1))
    assert unresolved_reading_notices(replace(content.source, notices=retained)) == ()
    instructional = ("MPO pictures are separate source pages in their original order; review each picture before inclusion.",)
    assert unresolved_reading_notices(replace(content.source, notices=instructional)) == ()
    # Content that was never extracted keeps gating.
    blocking = (
        "Item 1: External, missing or unsupported image. Export this drawing as PNG/JPEG and replace it after review.",
        "Item 2: Embedded document content was not executed. Review it in the original.",
        "Item 3: Embedded or unsupported Word object was not interpreted or executed. Review the exact source region in the original; supply an explicit safe replacement.",
        "Item 4: Unmapped native SmartArt: complete local text-only drawing could not be established.",
        "Item 5: This original item could not be read.",
        "2 embedded object/macro parts were not opened or executed.",
    )
    assert unresolved_reading_notices(replace(content.source, notices=blocking)) == blocking


def test_external_relationship_notice_gates_only_unfetched_content(monkeypatch, tmp_path):
    from app.monthly_report_source_readiness import unresolved_reading_notices
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = sources.ingest(profile, "synthetic-notes.txt",
                              b"Facility: Demo North\nService date: 2026-09-04\nSynthetic note.")
    notice = "word/document.xml: 1 external or unsafe relationships were not fetched."
    source = replace(content.source, notices=(notice,))
    # Without re-inspection evidence the notice stays blocking.
    assert unresolved_reading_notices(source) == (notice,)
    # Hyperlink-only relationships carry no package content: never a gate.
    assert unresolved_reading_notices(source, unfetched_content_parts=frozenset()) == ()
    # An unfetched external payload in that part may be missing content.
    assert unresolved_reading_notices(source, unfetched_content_parts=frozenset({"word/document.xml"})) == (notice,)


def test_unfetched_external_content_parts_distinguish_hyperlinks(tmp_path):
    import zipfile
    from app.monthly_report_import import inspect_docx, unfetched_external_content_parts
    document = Document()
    document.add_paragraph("Synthetic")
    path = tmp_path / "synthetic.docx"
    document.save(path)
    rels_name = "word/_rels/document.xml.rels"
    with zipfile.ZipFile(path) as packed:
        entries = {name: packed.read(name) for name in packed.namelist()}
    original_rels = entries[rels_name]
    hyperlink = ('<Relationship Id="rIdSynHyper"'
                 ' Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"'
                 ' Target="https://example.invalid" TargetMode="external"/>')
    image = ('<Relationship Id="rIdSynImage"'
             ' Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"'
             ' Target="https://example.invalid/synthetic.png" TargetMode="external"/>')
    unsafe_internal = ('<Relationship Id="rIdSynUnsafe"'
                       ' Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"'
                       ' Target="../../outside.png"/>')

    def rewritten(extra_rels):
        with zipfile.ZipFile(path) as packed:
            current = {name: packed.read(name) for name in packed.namelist()}
        current[rels_name] = original_rels.decode().replace(
            "</Relationships>", extra_rels + "</Relationships>").encode()
        with zipfile.ZipFile(path, "w") as replaced:
            for name, data in current.items():
                replaced.writestr(name, data)

    # Hyperlink-only external relationships: no notice, no gating parts.
    rewritten(hyperlink)
    assert unfetched_external_content_parts(path) == frozenset()
    assert not any("were not fetched" in notice for notice in inspect_docx(path).notices)
    # An unfetched external image may be missing content: notice and part.
    rewritten(image)
    assert unfetched_external_content_parts(path) == frozenset({"word/document.xml"})
    assert any("were not fetched" in notice for notice in inspect_docx(path).notices)
    # An unsafe internal image target is missing content exactly like an
    # unfetched external one: the gate must never clear it.
    rewritten(unsafe_internal)
    assert unfetched_external_content_parts(path) == frozenset({"word/document.xml"})
    assert any("were not fetched" in notice for notice in inspect_docx(path).notices)


def test_malformed_rels_part_retains_external_notice_without_crashing(monkeypatch, tmp_path):
    import zipfile
    from app.monthly_report_source_readiness import gating_reading_notices
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    document = Document()
    document.add_paragraph("Facility: Demo North\nService date: 2026-09-04\nSynthetic")
    original = BytesIO(); document.save(original)
    path = tmp_path / "synthetic.docx"
    path.write_bytes(original.getvalue())
    rels_name = "word/_rels/document.xml.rels"
    with zipfile.ZipFile(path) as packed:
        entries = {name: packed.read(name) for name in packed.namelist()}
    image = ('<Relationship Id="rIdSynImage"'
             ' Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"'
             ' Target="https://example.invalid/synthetic.png" TargetMode="external"/>')
    entries[rels_name] = entries[rels_name].decode().replace(
        "</Relationships>", image + "</Relationships>").encode()
    # A malformed relationship part elsewhere in the package: re-inspection
    # parses every .rels member and must not crash source rendering.
    entries["customXml/_rels/item1.xml.rels"] = b"<Relationships><Relationship Id='broken'"
    with zipfile.ZipFile(path, "w") as replaced:
        for name, data in entries.items():
            replaced.writestr(name, data)
    content, _ = sources.ingest(profile, "synthetic.docx", path.read_bytes())
    notice = "word/document.xml: 1 external or unsafe relationships were not fetched."
    assert notice in content.source.notices
    # Re-inspection cannot prove the links harmless, so the blocker is
    # retained instead of raising out of source-card rendering.
    assert gating_reading_notices(profile, content.source) == (notice,)


def test_hyphenated_part_external_notice_reinspects_and_clears(monkeypatch, tmp_path):
    import zipfile
    from app.monthly_report_source_readiness import gating_reading_notices
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    document = Document()
    document.add_paragraph("Facility: Demo North\nService date: 2026-09-04\nSynthetic")
    original = BytesIO(); document.save(original)
    path = tmp_path / "synthetic.docx"
    path.write_bytes(original.getvalue())
    with zipfile.ZipFile(path) as packed:
        entries = {name: packed.read(name) for name in packed.namelist()}
    # A hyphenated header part whose only external relationship is a
    # hyperlink, which carries no package content.
    entries["word/header-default.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p/></w:hdr>').encode()
    entries["word/_rels/header-default.xml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rIdSynHyper"'
        ' Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"'
        ' Target="https://example.invalid" TargetMode="External"/></Relationships>').encode()
    rels_name = "word/_rels/document.xml.rels"
    header = ('<Relationship Id="rIdSynHeader"'
              ' Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header"'
              ' Target="header-default.xml"/>')
    entries[rels_name] = entries[rels_name].decode().replace(
        "</Relationships>", header + "</Relationships>").encode()
    entries["[Content_Types].xml"] = entries["[Content_Types].xml"].decode().replace(
        "</Types>", '<Override PartName="/word/header-default.xml"'
        ' ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/></Types>').encode()
    with zipfile.ZipFile(path, "w") as replaced:
        for name, data in entries.items():
            replaced.writestr(name, data)
    content, _ = sources.ingest(profile, "synthetic.docx", path.read_bytes())
    # A stored notice from an older reader for the hyphenated header part:
    # hyperlink-only re-inspection must clear it, not block forever.
    notice = "word/header-default.xml: 1 external or unsafe relationships were not fetched."
    stored = replace(content.source, notices=(notice,))
    assert gating_reading_notices(profile, stored) == ()


def test_retained_drawing_notice_with_chart_failure_still_gates(monkeypatch, tmp_path):
    from app.monthly_report_source_readiness import unresolved_reading_notices
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = sources.ingest(profile, "synthetic-notes.txt",
                              b"Facility: Demo North\nService date: 2026-09-04\nSynthetic note.")
    drawing = ("Native Word drawing: preserve and review its complete page layout, or add a "
               "replacement picture. Nothing is executed during inspection.")
    # The retained drawing note alone never gates.
    assert unresolved_reading_notices(replace(content.source, notices=(f"Item 3: {drawing}",))) == ()
    # A chart-inspection failure appended to that note is content that was
    # not extracted; the retained prefix must not clear it.
    failures = (
        "Chart rId5 could not be read safely (XMLSyntaxError); review the original.",
        "Chart relationship rId5 has no safe local chart part; review the original drawing.",
        "Chart rId5 exceeds the 512 KiB chart-label inspection budget; review the original.",
        "Chart rId5 has more labels than the 64-item/4096-character review budget; the original is required.",
    )
    for failure in failures:
        notice = f"Item 3: {drawing} {failure}"
        assert unresolved_reading_notices(replace(content.source, notices=(notice,))) == (notice,)
    # Successfully read chart labels are review evidence, not a failure.
    labelled = (f"Item 3: {drawing} Chart rId5 has 2 review-only title/series/category label(s); "
                "numeric data and layout are not imported.")
    assert unresolved_reading_notices(replace(content.source, notices=(labelled,))) == ()


def test_ready_summary_does_not_mutate_read_or_render_originals(totals, monkeypatch):
    from app import monthly_report_ai as ai
    draft, content, _ = totals
    before = asdict(draft), content
    def forbidden(*args, **kwargs): pytest.fail("Readiness must not perform business work.")
    for module, name in ((sources, "source_bytes"), (sources, "page_image"), (library, "_atomic_write"),
                         (ai, "cached"), (ai, "reserve_call")):
        monkeypatch.setattr(module, name, forbidden)
    assert status(draft, content).resolved
    assert (asdict(draft), content) == before


def test_accepted_totals_summary_is_quiet_and_reopens_in_the_one_manager(monkeypatch, tmp_path):
    from test_monthly_report_ui import monthly
    from test_monthly_report_workorder_upload_ui import _upload
    app = monthly(monkeypatch, tmp_path)
    next(widget for widget in app.text_input if widget.label == "Prepared by").set_value("Synthetic editor").run()
    _upload(monkeypatch, b"Work Order,Date,Status,Facility\n001,2026-09-04,Completed,Demo North\n")
    app.run()
    next(button for button in app.button if button.label == "Add totals to summary").click().run()
    assert not app.exception
    # The selected-file summary and its native form stay mounted inside the
    # closed workspace, so closing does not discard browser-only form input.
    assert any("_source_manager_panel{display:none" in item.value for item in app.markdown)
    managers = [button for button in app.button if button.label == "Manage source files"]
    assert len(managers) == 1
    managers[0].click().run()
    assert not app.exception
    assert sum("work_orders.csv · Totals accepted" in item.value for item in app.caption) == 1
    assert any("_source_manager_panel{display:block" in item.value for item in app.markdown)
    assert not any("Review the extracted text or spreadsheet content" in item.value for item in app.caption)
    app.run()
    assert sum("work_orders.csv · Totals accepted" in item.value for item in app.caption) == 1
    assert any("_source_manager_panel{display:block" in item.value for item in app.markdown)
