"""The first batch of a fresh period combines every early-intake ingredient.

Issue #1169, verdict #1 (partially verified before this test): each ingredient
was covered in isolation, but no test staged the full combined batch as the
first batch of a fresh period. This test does exactly that, at the
unit/integration level, using the pinned imperfect-source QA pack:

- valid service text (QA_Vendor_Service_MixedPages.pdf)
- chemical readings (QA_Water_Treatment_MixedPages.pdf)
- image evidence (QA_Water_Treatment_ImageOnlyScan.pdf, image-only scan)
- malformed Word sibling (bad.docx, not an OOXML package)
- ambiguous facility/date (QA_Vendor_AmbiguousDate.pdf + QA_Chemical_DifferentSite.pdf)
- duplicate upload (the service PDF twice in one batch)
- changed source (same filename re-uploaded with changed bytes right after)

The fresh period is the QA prefill draft for 2026-09, which carries blocks but
no sources yet, so this batch is the period's first intake. The test asserts
each ingredient's outcome plus the cross-ingredient invariants: batch order is
preserved, every source occurs once, the priced/proposal pages stay unselected,
exact quantities and negations survive, unknown identity/date never defaults
to the first site, the period snapshot is not mutated, and no paid reader is
called. Served/hosted evidence (verdict #7) is out of scope here.
"""
import hashlib
from io import BytesIO
from zipfile import ZipFile
import json

import pytest
import pymupdf as fitz

from app import monthly_report_ai as ai
from app import monthly_report_library as library
from app import monthly_report_sources as sources
from app import monthly_report_qa_fixture as fixtures
from app.monthly_report_qa_imperfect_docs import load_pack
from app.monthly_report_testing import isolated
from app.monthly_report_source_details import facility_choice
from app.monthly_report_source_manifest import source_manifest
from app.monthly_report_model import (
    BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, SectionSpec,
)


def _pack_evidence():
    with ZipFile(BytesIO(load_pack())) as archive:
        manifest = json.loads(archive.read("MANIFEST.json"))
        return {item["name"]: archive.read(item["name"]) for item in manifest["files"]}


def _indexed(ledger):
    keys = [item.key for item in ledger.items]
    assert len(keys) == len(set(keys)), "Each source occurrence must be counted once"
    return {item.key: item for item in ledger.items}


def _draft_for(profile, period, item, block):
    section = SectionSpec("activity", "2", "Monthly Activity",
                          (BlockSpec(block.key, "rich_text"),))
    return ReportDraft(profile, period, "Synthetic QA Operator", (section,),
                       (block,), sources=(item,), synthetic=True)


def test_first_batch_of_fresh_period_combines_all_early_intake_ingredients(
        monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))

    def deny_paid(*args, **kwargs):
        raise AssertionError("The combined first batch must not call a paid reader")
    monkeypatch.setattr(ai, "reserve_call", deny_paid)

    with isolated("e" * 32):
        evidence = _pack_evidence()
        profile = fixtures.profile()
        period = fixtures.PERIOD
        assert period == ReportPeriod(2026, 9)
        fixtures.prepare("prefill")
        before = library.load_snapshot(fixtures.CONTRACT, profile.key, period)
        # Fresh period: the prefill draft carries blocks but no sources yet.
        assert before.draft.sources == ()

        batch = (
            ("QA_Vendor_Service_MixedPages.pdf",
             evidence["QA_Vendor_Service_MixedPages.pdf"]),
            ("QA_Water_Treatment_MixedPages.pdf",
             evidence["QA_Water_Treatment_MixedPages.pdf"]),
            ("QA_Water_Treatment_ImageOnlyScan.pdf",
             evidence["QA_Water_Treatment_ImageOnlyScan.pdf"]),
            ("bad.docx", b"not an OOXML package"),
            ("QA_Vendor_AmbiguousDate.pdf",
             evidence["QA_Vendor_AmbiguousDate.pdf"]),
            ("QA_Chemical_DifferentSite.pdf",
             evidence["QA_Chemical_DifferentSite.pdf"]),
            ("QA_Vendor_Service_MixedPages.pdf",
             evidence["QA_Vendor_Service_MixedPages.pdf"]),
        )
        contents, messages = sources.ingest_batch(profile, batch)

        # Batch order is preserved and every accepted source occurs exactly once.
        assert [c.source.filename for c in contents] == [
            "QA_Vendor_Service_MixedPages.pdf",
            "QA_Water_Treatment_MixedPages.pdf",
            "QA_Water_Treatment_ImageOnlyScan.pdf",
            "QA_Vendor_AmbiguousDate.pdf",
            "QA_Chemical_DifferentSite.pdf",
        ]
        by_name = {c.source.filename: c.source for c in contents}

        # Duplicate upload: skipped, never a second occurrence.
        assert any("Duplicate skipped: QA_Vendor_Service_MixedPages.pdf" in m
                   for m in messages)

        # Malformed Word sibling: rejected, and no raw file is left behind.
        assert any("Not read: bad.docx" in m for m in messages)
        bad_path = sources._path(profile, hashlib.sha256(b"not an OOXML package").hexdigest(),
                                 ".docx")
        assert not bad_path.exists()

        # Valid service text (F15a): exact quantity and negation survive, and the
        # priced proposal page stays unselected.
        vendor = by_name["QA_Vendor_Service_MixedPages.pdf"]
        assert vendor.selected_pages == (1,)
        assert "25.1 PSID" in vendor.page_texts[0]
        assert "No replacement or repair was approved" in vendor.page_texts[0]
        assert "is not a completed repair" in vendor.page_texts[0]
        assert "$4,875.00" not in vendor.page_texts[0]
        assert sources.source_bytes(profile, vendor) == evidence["QA_Vendor_Service_MixedPages.pdf"]

        # Chemical readings (F15a/F15c): Legionella pending and above-range
        # chlorides survive; only the technical page is selected, the trend
        # chart page is held for a visual check.
        water = by_name["QA_Water_Treatment_MixedPages.pdf"]
        assert water.selected_pages == (1,)
        assert 2 in water.needs_vision
        assert "Legionella" in water.page_texts[0]
        assert "340" in water.page_texts[0] and "Above range" in water.page_texts[0]
        assert "No chemical correction is claimed as complete" in " ".join(
            water.page_texts[0].split())

        # Image evidence (F15c): the image-only scan is held for a visual check,
        # never silently approved and never assigned a site by default.
        scan = by_name["QA_Water_Treatment_ImageOnlyScan.pdf"]
        assert scan.selected_pages == ()
        assert scan.needs_vision == (1,)
        assert scan.facility == "" and facility_choice(scan, profile) == ""
        assert not scan.page_texts[0].strip() or "SYNTHETIC LAB SCAN" in scan.page_texts[0]

        # Ambiguous facility/date: the invalid date and planned status survive
        # verbatim, and the unknown date is left unknown for review, never
        # silently replaced by the service date.
        ambiguous = by_name["QA_Vendor_AmbiguousDate.pdf"]
        assert "Invalid date" in ambiguous.page_texts[0]
        assert "Planned" in ambiguous.page_texts[0]
        assert ambiguous.service_date == ""
        assert "no repair was performed" in ambiguous.page_texts[0]

        # Foreign site: Demo South readings stay bound to their own site, are
        # never defaulted to the first site, and the priced page stays unselected.
        foreign = by_name["QA_Chemical_DifferentSite.pdf"]
        assert foreign.selected_pages == (1,)
        assert "Demo South" in foreign.page_texts[0]
        assert foreign.facility == "Demo South" and facility_choice(foreign, profile) == "qa-south"
        # Under a North-only scope the same physical masthead is not authority
        # to route to North. No comparison mention or filename may relabel it.
        from dataclasses import replace
        from app.monthly_report_source_details import KEEP_FACILITY
        north_only = replace(profile, facilities=profile.facilities[:1])
        assert facility_choice(foreign, north_only) == KEEP_FACILITY
        assert "$1,260.00" not in foreign.page_texts[0]
        assert "must NOT migrate to" in foreign.page_texts[0]

        # The first batch does not mutate the fresh period's saved draft.
        assert library.load_snapshot(fixtures.CONTRACT, profile.key, period) == before

        # Changed source: the same filename re-uploaded with changed bytes is
        # accepted as a new source without rewriting the accepted original.
        with fitz.open() as changed_doc:
            changed_doc.new_page().insert_text(
                (72, 72), "Updated synthetic service reading 26.0 PSID.")
            changed_raw = changed_doc.tobytes()
        changed_contents, changed_messages = sources.ingest_batch(
            profile,
            (("QA_Vendor_Service_MixedPages.pdf", changed_raw),),
            tuple(contents),
        )
        assert not changed_messages
        assert len(changed_contents) == len(contents) + 1
        changed = next(c.source for c in changed_contents
                       if c.source.sha256 != vendor.sha256
                       and c.source.filename == vendor.filename)
        assert sources.source_bytes(profile, vendor) == \
            evidence["QA_Vendor_Service_MixedPages.pdf"]
        assert sources.source_bytes(profile, changed) == changed_raw
        assert "26.0 PSID" in changed.page_texts[0]

        # End to end: the vendor source arrives with its service date unknown,
        # so a reviewer supplies the date printed on the source itself; reviewed
        # text built on that corrected source goes stale once the source is
        # replaced, and the old source is blocked.
        from datetime import date as _date
        from app.monthly_report_source_details import correct_source_details
        reviewed_source = correct_source_details(
            vendor, profile, _date(2026, 9, 16), profile.facilities[0].key)
        assert reviewed_source.sha256 == vendor.sha256
        assert reviewed_source.service_date == "2026-09-16"
        ref = sources.source_reference(reviewed_source, 1)
        block = ResolvedBlock(
            "activity_summary", "Human", text=reviewed_source.page_texts[0],
            references=(ref,), ai_written=True,
            ai_evidence_fingerprint=ai.evidence_fingerprint((reviewed_source,), (ref,)))
        block = ai.reviewed_block(block, (reviewed_source,))
        draft = _draft_for(profile, period, reviewed_source, block)
        accepted = source_manifest(draft, reviewed_source,
                                   sources.SourceContent(reviewed_source))
        assert _indexed(accepted)["page:1"].status == "extracted"
        replaced = _draft_for(profile, period, changed, block)
        result = _indexed(source_manifest(
            replaced, changed, sources.SourceContent(changed)))
        assert result["page:1"].status != "extracted"
        assert result["page:1"].source_hash == changed.sha256
        assert _indexed(source_manifest(
            replaced, changed, sources.SourceContent(reviewed_source))
        )["source:replaced"].status == "blocked"
