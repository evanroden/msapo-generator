"""#1418: every append of page images checks what the report already holds."""
from app import monthly_report_section_uploads as section_uploads
from app.monthly_report_model import ResolvedBlock, synthetic_profiles


def test_page_count_and_bytes_count_only_page_destinations_and_reads_missing_assets(monkeypatch):
    profile = synthetic_profiles()[0]
    stored = {"c" * 64: b"x" * 7}
    from app import monthly_report_library as library
    monkeypatch.setattr(library, "read_asset", lambda contract, key, ref: stored[ref])
    blocks = {
        "improvements": ResolvedBlock("improvements", "", asset_hashes=("a" * 64, "c" * 64)),
        "water_reports": ResolvedBlock("water_reports", "", asset_hashes=("b" * 64,)),
        "cover_photo": ResolvedBlock("cover_photo", "", asset_hashes=("d" * 64,)),
    }
    assets = {"a" * 64: b"x" * 3, "b" * 64: b"x" * 5}
    assert section_uploads.report_page_count(blocks) == 3
    assert section_uploads.report_page_bytes(profile, blocks, assets) == 15
    assert (section_uploads.report_page_count({}), section_uploads.report_page_bytes(profile, {}, None)) == (0, 0)


def test_activity_reader_pages_pass_the_remaining_budget():
    # The Activity reader appends pictures to "improvements" beside pages the
    # report already holds; it must not prepare them against a fresh allowance.
    from pathlib import Path
    text = Path(section_uploads.__file__).with_name("monthly_report_upload_ui.py").read_text()
    start = text.index('tuple((content.source.id, "improvements") for content in selected')
    call = text[text.rindex("sources.prepare_pages(", 0, start):start + 400]
    assert "remaining_image_bytes=" in call
    assert "report_page_bytes(profile, blocks, assets)" in text[start - 1200:start]
    assert "report_page_count(blocks) + adding" in text[start - 1200:start]
