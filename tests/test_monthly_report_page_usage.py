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


def _stored_assets(monkeypatch, tmp_path, sizes):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app import monthly_report_library as library
    profile = synthetic_profiles()[0]
    refs, stored = [], {}
    for i, size in enumerate(sizes):
        ref = f"{i + 1:064d}" + ".png"
        stored[ref] = bytes([i + 1]) * size
        refs.append(ref)
    monkeypatch.setattr(library, "read_asset", lambda contract, key, ref: stored[ref])
    return profile, refs


def test_detailed_add_budget_counts_attached_blocks(monkeypatch, tmp_path):
    from app.monthly_report_upload_ui import _remaining_image_budget
    from app.monthly_report_size_limits import MAX_PREPARED_IMAGES_BYTES
    profile, (held,) = _stored_assets(monkeypatch, tmp_path, (700,))
    attached = {"water_reports": ResolvedBlock("water_reports", "", asset_hashes=(held,))}
    assert _remaining_image_budget(profile, attached, None, None) == MAX_PREPARED_IMAGES_BYTES - 700


def test_detailed_add_budget_falls_back_to_scope_draft(monkeypatch, tmp_path):
    from app.monthly_report_upload_ui import _remaining_image_budget
    from app.monthly_report_size_limits import MAX_PREPARED_IMAGES_BYTES
    profile, (held,) = _stored_assets(monkeypatch, tmp_path, (400,))
    scope = type("Draft", (), {"blocks": (ResolvedBlock("mbcx_report", "", asset_hashes=(held,)),)})
    assert _remaining_image_budget(profile, None, scope, None) == MAX_PREPARED_IMAGES_BYTES - 400
    assert _remaining_image_budget(profile, None, None, None) == MAX_PREPARED_IMAGES_BYTES


def test_detailed_add_budget_frees_only_the_held_outgoing_batch(monkeypatch, tmp_path):
    from app.monthly_report_upload_ui import _remaining_image_budget
    from app.monthly_report_size_limits import MAX_PREPARED_IMAGES_BYTES
    profile, (kept, outgoing, unsaved) = _stored_assets(monkeypatch, tmp_path, (600, 500, 300))
    attached = {"water_reports": ResolvedBlock("water_reports", "", asset_hashes=(kept, outgoing))}
    batch = {"water_reports": ResolvedBlock("water_reports", "", asset_hashes=(outgoing, unsaved))}
    # Only the outgoing ref the held report actually contains is freed; the
    # never-saved part of the batch stays counted against the allowance.
    assert _remaining_image_budget(profile, attached, None, ("sig", batch)) == MAX_PREPARED_IMAGES_BYTES - 600


def test_detailed_add_passes_the_remaining_budget():
    # The detailed editor's Add appends beside pages the report already
    # holds; it must not prepare them against a fresh allowance (#1418).
    from pathlib import Path
    import app.monthly_report_upload_ui as uploads
    text = Path(uploads.__file__).read_text()
    start = text.index('if st.button("Add selected pages and tables to report"')
    call = text[start:text.index("blocks.update", start)]
    assert "remaining_image_bytes=_remaining_image_budget(" in call
