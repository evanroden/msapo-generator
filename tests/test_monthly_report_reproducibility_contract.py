"""Synthetic accepted-state assembly, including a saved and pinned native design.

These are audits of the current official assembler, not a replacement report
generator or permission to bypass preflight. No real client source is used.
"""
from dataclasses import replace
from io import BytesIO
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED
from hashlib import sha256

import pytest
import pymupdf as fitz
from docx import Document
from PIL import Image

from app.monthly_report_docx import assemble_docx, generate_report
from app.monthly_report_model import (
    BlockSpec, ColumnSpec, ReportDraft, ReportFollowUp, ReportPeriod, ReportSource, ReportTable, ResolvedBlock,
    profile_sections, synthetic_draft, synthetic_profiles,
)
from app.monthly_report_reproducibility import (
    canonical_input_manifest, canonical_docx_manifest, verify_repeated_assembly,
)
from app.monthly_report_sources import source_reference
from tests.conftest import requires_libreoffice
from test_monthly_report_designs import master_reference


@pytest.fixture(autouse=True)
def isolated_accepted_assembly(monkeypatch, tmp_path):
    """Actual interpretation entry points must stay outside accepted assembly."""
    from app import monthly_report_ai as ai
    from app import monthly_report_sources as sources
    from app import ocr

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-used")

    def forbidden(*args, **kwargs):
        pytest.fail("Accepted report assembly called an unapproved source reader or model")

    for module, name in ((sources, "ingest"), (sources, "suggest_facts"),
                         (ocr, "extract_text"), (ocr, "_ocr_request"), (ai, "request_json")):
        # Default raising=True also fails if a supposedly guarded API disappears.
        monkeypatch.setattr(module, name, forbidden)


def illustration(color="navy"):
    image = BytesIO()
    Image.new("RGB", (160, 100), color).save(image, format="PNG")
    return image.getvalue()


def fixture_variant(kind):
    profiles = synthetic_profiles()
    profile = profiles[{"single": 0, "two_sites": 1, "regional_images": 2}[kind]]
    draft = synthetic_draft(profile, ReportPeriod(2026, 9))
    image = b""
    if kind == "single":
        return draft, None
    if kind == "two_sites":
        sections = tuple(replace(section, included=section.key not in
                        ("water", "training", "rfi")) for section in draft.sections)
        return replace(draft, sections=sections), None
    image = illustration()
    table = BlockSpec("work_orders", "table", columns=(
        ColumnSpec("wo", "WO #"), ColumnSpec("status", "Status")))
    activity = next(section for section in draft.sections if section.key == "activity")
    updated_activity = replace(activity, blocks=(
        BlockSpec("activity_summary", "rich_text"), table),
        divider_asset="synthetic-divider.png")
    sections = tuple(updated_activity if section.key == "activity" else section
                     for section in draft.sections)
    blocks = tuple(block for block in draft.blocks if block.key != "demo_activity") + (
        ResolvedBlock("activity_summary", "This month",
                      text="Synthetic operators verified two work orders."),
        ResolvedBlock("work_orders", "This month",
                      rows=(("0007", "Open"), ("0008", "Completed")),
                      extra_tables=(ReportTable(("Part", "Reading"),
                                                (("Pump", "0"), ("Valve", ""))),)),
    )
    return replace(draft, sections=sections, blocks=blocks), lambda ref: image


@pytest.mark.parametrize("kind", ("single", "two_sites", "regional_images"))
def test_three_report_variants_produce_stable_content_and_selected_sections(kind):
    draft, loader = fixture_variant(kind)
    receipt = verify_repeated_assembly(draft, asset_loader=loader)
    assert len(receipt["input_sha256"]) == len(receipt["docx_content_sha256"]) == 64
    assert receipt["sections"]
    assert receipt["sections"][0] == ("organization", "1")
    original = assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint,
                             asset_loader=loader)
    doc = Document(BytesIO(original))
    titles = {section.key: section.title for section in draft.sections}
    assert [paragraph.text for paragraph in doc.paragraphs
            if paragraph.style.name == "Heading 1"] == [
        f"{number}. {titles[key]}" for key, number in receipt["sections"]]
    if kind == "two_sites":
        assert not any(k in ("water", "training", "rfi") for k, _ in receipt["sections"])
        assert ("proposals", "9") in receipt["sections"]
    if kind == "regional_images":
        assert ("activity", "2") in receipt["sections"]
        texts = " ".join(p.text for p in doc.paragraphs)
        assert "Synthetic operators verified two work orders." in texts
        assert [tuple(tuple(cell.text for cell in row.cells) for row in table.rows)
                for table in doc.tables] == [
            (("WO #", "Status"), ("0007", "Open"), ("0008", "Completed")),
            (("Part", "Reading"), ("Pump", "0"), ("Valve", "")),
        ]
        manifest = canonical_docx_manifest(original)["manifest"]
        # Divider artwork is intentionally re-encoded as a print-sized JPEG;
        # the semantic output records those actual embedded bytes, not the
        # unmodified source PNG checksum.
        assert manifest["media_sha256"]
        assert any(entry[0] == "p" and entry[5]
                   for part, entries in manifest["stories"] for entry in entries
                   if part == "word/document.xml")
    assert not draft.sources  # no private or unreviewed source interpretation


def test_content_manifest_ignores_volatile_package_timestamps_but_detects_rows():
    draft, loader = fixture_variant("regional_images")
    original = assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint,
                             asset_loader=loader)
    before = canonical_docx_manifest(original)
    output = BytesIO()
    with ZipFile(BytesIO(original)) as z, ZipFile(output, "w") as copy:
        for item in z.infolist():
            info = ZipInfo(item.filename, date_time=(2025, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            copy.writestr(info, z.read(item.filename))
    assert original != output.getvalue()
    assert canonical_docx_manifest(output.getvalue()) == before
    changed = replace(draft, blocks=tuple(
        replace(b, rows=(("0007", "Open"), ("0008", "Open")))
        if b.key == "work_orders" else b for b in draft.blocks))
    other = assemble_docx(changed, acknowledged_fingerprint=changed.fingerprint,
                          asset_loader=loader)
    assert canonical_docx_manifest(other)["sha256"] != before["sha256"]


def test_unrelated_source_interpretation_is_not_promoted_into_accepted_report():
    draft, _ = fixture_variant("single")
    original = assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint)
    incoming = ReportSource("synthetic-one", "unapproved.csv", "a" * 64, ".csv",
                            page_texts=("Proposed unchecked claim.",))
    different = replace(incoming, page_texts=("Other unreviewed interpretation.",))
    first = replace(draft, sources=(incoming,))
    second = replace(draft, sources=(different,))
    one = assemble_docx(first, acknowledged_fingerprint=first.fingerprint)
    two = assemble_docx(second, acknowledged_fingerprint=second.fingerprint)
    assert canonical_docx_manifest(original) == canonical_docx_manifest(one)
    assert canonical_docx_manifest(one) == canonical_docx_manifest(two)
    assert canonical_input_manifest(first) == canonical_input_manifest(second)


def test_selected_source_provenance_is_pinned_without_model_reinterpretation():
    draft, _ = fixture_variant("single")
    source = ReportSource("synthetic-one", "synthetic-evidence.pdf", "a" * 64, ".pdf",
                          page_texts=("Original supporting report page.",),
                          selected_pages=(1,))
    ref = source_reference(source, 1)
    activity = next(s for s in draft.sections if s.key == "activity")
    amended = replace(activity, blocks=(BlockSpec("activity_summary", "rich_text"),))
    revised = replace(draft, sections=tuple(amended if s.key == "activity" else s
                                          for s in draft.sections),
                      blocks=(*draft.blocks, ResolvedBlock(
                          "activity_summary", "This month",
                          text="A human accepted this single synthetic observation.",
                          references=(ref,))),
                      sources=(source,))
    record = canonical_input_manifest(revised)["manifest"]
    assert record["sources"] == [(source.id, source.sha256, source.fingerprint)]
    assert record["sections"][1]["blocks"][0][3]["references"] == (ref,)
    # Original source metadata changes invalidate the provenance identity,
    # but do not automatically revise the human-accepted paragraph.
    changed_source = replace(source, page_texts=("A different proposed claim.",))
    changed = replace(revised, sources=(changed_source,))
    assert canonical_input_manifest(changed)["sha256"] != canonical_input_manifest(revised)["sha256"]
    assert next(b for b in changed.blocks if b.key == "activity_summary").text == (
        "A human accepted this single synthetic observation.")


def test_generation_never_needs_a_new_source_reader_response():
    draft, loader = fixture_variant("regional_images")
    result = verify_repeated_assembly(draft, asset_loader=loader)
    assert result["sections"][1] == ("activity", "2")


def confirmed_followup(draft, category, *, included=True, changed=False):
    from app.monthly_report_followups import confirmation

    item = ReportFollowUp(
        "synthetic-accepted-item", category,
        "Revised synthetic equipment scope." if changed else "Original synthetic equipment scope.",
        draft.period.key, status="ongoing" if category == "issue" else "pending",
        update="Revised synthetic follow-up." if changed else "Original synthetic follow-up.",
        included=included, update_period=draft.period.key if category == "issue" else "",
    )
    return replace(item, reviewed_fingerprint=confirmation(item, draft.period))


@pytest.mark.parametrize("category", ("issue", "proposal"))
@pytest.mark.parametrize("included", (False, True), ids=("left-out", "accepted"))
def test_followup_decisions_control_input_identity_and_actual_output(category, included):
    draft, _ = fixture_variant("single")
    owner = "issues" if category == "issue" else "proposals"
    first_item = confirmed_followup(draft, category, included=included)
    second_item = confirmed_followup(draft, category, included=included, changed=True)
    sections = tuple(replace(section, included=included) if section.key == owner else section
                     for section in draft.sections)
    first = replace(draft, sections=sections, follow_ups=(first_item,))
    second = replace(first, follow_ups=(second_item,))
    first_input, second_input = canonical_input_manifest(first), canonical_input_manifest(second)
    first_word = assemble_docx(first, acknowledged_fingerprint=first.fingerprint)
    second_word = assemble_docx(second, acknowledged_fingerprint=second.fingerprint)
    first_output, second_output = canonical_docx_manifest(first_word), canonical_docx_manifest(second_word)
    first_text = "\n".join(paragraph.text for paragraph in Document(BytesIO(first_word)).paragraphs)
    second_text = "\n".join(paragraph.text for paragraph in Document(BytesIO(second_word)).paragraphs)
    if included:
        assert first_input["sha256"] != second_input["sha256"]
        assert first_output["sha256"] != second_output["sha256"]
        assert first_item.text in first_text and first_item.update in first_text
        assert second_item.text in second_text and second_item.update in second_text
        assert first_item.text not in second_text
    else:
        assert first_input == second_input and first_output == second_output
        assert first_item.text not in first_text and first_item.update not in first_text
        assert second_item.text not in second_text and second_item.update not in second_text


@pytest.mark.parametrize("category", ("issue", "proposal"))
def test_verifier_preserves_preflight_for_included_followup_in_an_omitted_section(category):
    from app.monthly_report_checks import preflight

    draft, _ = fixture_variant("single")
    owner = "issues" if category == "issue" else "proposals"
    hidden = replace(draft, sections=tuple(
        replace(section, included=False) if section.key == owner else section
        for section in draft.sections), follow_ups=(confirmed_followup(draft, category),))
    refusal = next(check for check in preflight(hidden) if check.code == "follow_up_section")
    assert refusal.blocking
    with pytest.raises(ValueError) as blocked:
        verify_repeated_assembly(hidden)
    assert refusal.message in str(blocked.value)


def test_saved_native_report_keeps_pinned_design_and_accepted_content_after_default_changes(tmp_path):
    from app import monthly_report_designs as designs
    from app import monthly_report_library as library

    original = master_reference(tmp_path, marker="Pinned synthetic design")
    original_bytes = original.read_bytes()
    first_hash = designs.install_master(original, actor="Synthetic Editor", expected_revision=0)
    profile = designs.pin(synthetic_profiles()[0])
    accepted = ResolvedBlock("activity_summary", "This month",
                             text="Human-accepted synthetic pump inspection: no follow-up required.")
    draft = ReportDraft(profile, ReportPeriod(2026, 9), "Synthetic Editor",
                        profile_sections(profile), (accepted,), synthetic=True)
    saved = library.save_snapshot(draft, expected_revision=0, entered_editor="Synthetic Editor")
    args = (profile.contract, profile.key, draft.period)
    reopened = library.load_snapshot(*args)
    assert reopened == saved and reopened.draft == draft
    pinned = designs.source_for(reopened.draft.profile)
    assert pinned.read_bytes() == original_bytes
    assert sha256(original_bytes).hexdigest() == first_hash
    before_input = canonical_input_manifest(reopened.draft)
    assert before_input["manifest"]["design"] == {
        "kind": "pinned_native", "reference": first_hash,
        "template_key": designs.MASTER_PREFIX + first_hash,
        "bytes_sha256": first_hash,
    }
    before = verify_repeated_assembly(reopened.draft)
    before_word = assemble_docx(reopened.draft,
                                acknowledged_fingerprint=reopened.draft.fingerprint)
    snapshots = library._profile_path(profile.contract, profile.key, snapshots=True)
    stored = {path.relative_to(snapshots): path.read_bytes()
              for path in snapshots.rglob("*") if path.is_file()}

    # Only this temporary store's default changes; the saved version stays pinned.
    replacement = master_reference(tmp_path, "new-default", "Later synthetic design")
    second_hash = designs.install_master(replacement, actor="Synthetic Editor", expected_revision=1)
    assert second_hash != first_hash
    assert designs.pin(synthetic_profiles()[0]).template == designs.MASTER_PREFIX + second_hash
    after = library.load_snapshot(*args)
    assert after == reopened == library.load_snapshot_version(*args, saved.revision)
    assert designs.pin(after.draft.profile) == profile
    assert designs.source_for(after.draft.profile) == pinned
    assert pinned.read_bytes() == original_bytes == original.read_bytes()
    assert canonical_input_manifest(after.draft) == before_input
    again = verify_repeated_assembly(after.draft)
    assert again["input_sha256"] == before["input_sha256"]
    assert again["docx_content_sha256"] == before["docx_content_sha256"]
    after_word = assemble_docx(after.draft, acknowledged_fingerprint=after.draft.fingerprint)
    assert canonical_docx_manifest(after_word) == canonical_docx_manifest(before_word)
    output = Document(BytesIO(after_word))
    paragraphs = [paragraph.text for paragraph in output.paragraphs]
    assert paragraphs.count(accepted.text) == 1
    assert "Source-only content" not in paragraphs
    assert after.draft.blocks == (accepted,)
    assert {path.relative_to(snapshots): path.read_bytes()
            for path in snapshots.rglob("*") if path.is_file()} == stored


def test_verifier_rejects_changed_content_from_the_second_assembly(monkeypatch):
    from app import monthly_report_docx as writer

    draft, _ = fixture_variant("single")
    changed = replace(draft, blocks=tuple(
        replace(block, text="Synthetic unexpected second-assembly change.")
        if block.key == "demo_activity" else block for block in draft.blocks))
    original_assemble = writer.assemble_docx
    calls = []

    def inconsistent(current, *, acknowledged_fingerprint, asset_loader=None):
        assert current == draft and acknowledged_fingerprint == draft.fingerprint
        calls.append(current)
        selected = draft if len(calls) == 1 else changed
        return original_assemble(selected, acknowledged_fingerprint=selected.fingerprint,
                                 asset_loader=asset_loader)

    monkeypatch.setattr(writer, "assemble_docx", inconsistent)
    with pytest.raises(ValueError, match="different Word content"):
        verify_repeated_assembly(draft)
    assert len(calls) == 2


def test_verifier_rejects_asset_input_changed_during_assembly(monkeypatch):
    from app import monthly_report_docx as writer

    draft, _ = fixture_variant("regional_images")
    assets = {"raw": illustration()}
    original_assemble = writer.assemble_docx
    calls = []

    def changed_input(current, *, acknowledged_fingerprint, asset_loader=None):
        result = original_assemble(current, acknowledged_fingerprint=acknowledged_fingerprint,
                                   asset_loader=asset_loader)
        calls.append(current)
        if len(calls) == 2:
            assets["raw"] = illustration("green")
        return result

    monkeypatch.setattr(writer, "assemble_docx", changed_input)
    with pytest.raises(ValueError, match="Canonical report data or pinned template changed"):
        verify_repeated_assembly(draft, asset_loader=lambda reference: assets["raw"])
    assert len(calls) == 2


@requires_libreoffice
@pytest.mark.parametrize("kind", ("single", "two_sites", "regional_images"))
def test_real_downloadable_word_and_pdf_semantics_reproduce_for_same_report(
        monkeypatch, tmp_path, kind):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    draft, loader = fixture_variant(kind)
    from app import monthly_report_library as library
    from app import monthly_report_sources as sources

    activity_key = "activity_summary" if kind == "regional_images" else "demo_activity"
    accepted_text = "Synthetic editor confirmed the pump remains operational."
    rejected_text = "Synthetic rejected proposal: the pump stopped operating."
    # Seed the isolated store with actual synthetic originals. Intake itself
    # is intentionally unavailable under the fail-on-reader fixture.
    def saved_source(key, text, classification):
        raw = text.encode("utf-8")
        source = ReportSource(
            key, key + ".txt", sha256(raw).hexdigest(), ".txt",
            classification=classification, confidence="high",
            facility=draft.profile.facilities[0].title,
            service_date=draft.period.start.isoformat(),
            page_texts=(text,),
        )
        path = sources._path(draft.profile, source.sha256, source.suffix)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return source, raw

    accepted, accepted_raw = saved_source(
        "synthetic-accepted", "Synthetic pump inspection found no fault.", "Vendor service")
    rejected, rejected_raw = saved_source(
        "synthetic-conflict", rejected_text, "Reference only")
    reference = source_reference(accepted, 1)
    draft = replace(draft, sources=(accepted, rejected), blocks=tuple(
        replace(block, text=accepted_text, references=(reference,))
        if block.key == activity_key else block for block in draft.blocks))
    assets = ()
    if kind == "regional_images":
        raw = loader("synthetic-divider.png")
        asset = library.asset_reference(raw, "png")
        draft = replace(draft, sections=tuple(
            replace(section, divider_asset=asset) if section.divider_asset else section
            for section in draft.sections))
        assets = ((asset, raw),)
        def loader(ref):
            return library.read_asset(draft.profile.contract, draft.profile.key, ref)

    saved = library.save_snapshot(draft, expected_revision=0, assets=assets,
                                  entered_editor="Synthetic Editor")
    args = (draft.profile.contract, draft.profile.key, draft.period)
    reopened = library.load_snapshot(*args)
    assert reopened == saved
    draft = reopened.draft
    before = canonical_input_manifest(draft, asset_loader=loader)
    assert before["manifest"]["sources"] == [(accepted.id, accepted.sha256, accepted.fingerprint)]
    before_sources = tuple((s.id, s.sha256, s.fingerprint) for s in draft.sources)
    first = generate_report(draft, acknowledged_fingerprint=draft.fingerprint,
                            asset_loader=loader)
    second = generate_report(draft, acknowledged_fingerprint=draft.fingerprint,
                             asset_loader=loader)
    assert first.pdf and second.pdf, (first.pdf_error, second.pdf_error)
    assert canonical_input_manifest(draft, asset_loader=loader) == before
    assert tuple((s.id, s.sha256, s.fingerprint) for s in draft.sources) == before_sources
    assert library.load_snapshot(*args) == saved
    assert library.load_snapshot_version(*args, saved.revision) == saved
    assert sources.source_bytes(draft.profile, accepted) == accepted_raw
    assert sources.source_bytes(draft.profile, rejected) == rejected_raw
    assert canonical_docx_manifest(first.docx) == canonical_docx_manifest(second.docx)
    for package in (first, second):
        paragraphs = [p.text for p in Document(BytesIO(package.docx)).paragraphs]
        assert paragraphs.count(accepted_text) == 1
        assert all(rejected_text not in p for p in paragraphs)
    with fitz.open(stream=first.pdf, filetype="pdf") as left, fitz.open(
            stream=second.pdf, filetype="pdf") as right:
        assert len(left) == len(right)
        assert tuple(page.get_text() for page in left) == tuple(page.get_text() for page in right)
        assert tuple((page.rect.width, page.rect.height) for page in left) == tuple(
            (page.rect.width, page.rect.height) for page in right)
        # Compare visible positioning without relying on volatile PDF object IDs.
        def placement(pdf):
            return tuple((
                tuple((tuple(round(v, 2) for v in word[:4]), word[4])
                      for word in page.get_text("words")),
                tuple(sorted(tuple(round(v, 2) for v in image["bbox"])
                             for image in page.get_image_info())),
            ) for page in pdf)
        assert placement(left) == placement(right)
        for pdf in (left, right):
            text = " ".join(" ".join(page.get_text().split()) for page in pdf)
            assert " ".join(accepted_text.split()) in text
            assert rejected_text not in text
        if kind == "regional_images":
            assert any(page.get_image_info() for page in left)
