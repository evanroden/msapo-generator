"""Round 18 #300: six distinct ordinary photos, density and output retention.

Synthetic component/output coverage only; not a hosted or physical-device run.
"""
from dataclasses import replace
from io import BytesIO
from pathlib import Path

from docx import Document
import numpy as np
from PIL import Image
import pymupdf as fitz
import pytest

from app import monthly_report_library as library, pdf_converter
from app.monthly_report_asset_review import approve_all_assets
from app.monthly_report_docx import assemble_docx
from app.monthly_report_model import (
    BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, SectionSpec,
    synthetic_profiles,
)
from app.monthly_report_photo_controls import (
    move_photo, photo_move_request, photo_order_identity,
)
from app.monthly_report_render_compat import rendering_docx


COLORS = ((255, 0, 255), (0, 255, 0), (255, 120, 0),
          (0, 255, 255), (255, 0, 0), (90, 0, 255))
MANUAL = "Independent manual Activity remains unchanged."


def _markers(raw):
    with Image.open(BytesIO(raw)) as image:
        pixels = np.asarray(image.convert("RGB"), dtype=np.int16)
    # Large flat fields survive ordinary image scaling and PDF compression.
    return frozenset(index for index, color in enumerate(COLORS)
                     if np.count_nonzero(np.all(
                         np.abs(pixels - np.asarray(color)) <= 12, axis=2)) > 500)


@pytest.mark.parametrize("density", range(1, 7))
def test_six_photos_density_order_caption_reopen_and_output(
        density, monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "library"))
    profile, period = synthetic_profiles()[0], ReportPeriod(2026, 9)
    assets = {}
    for index, color in enumerate(COLORS):
        stream = BytesIO()
        # Alternate portrait and landscape to exercise aspect-fit.
        size = (240, 160) if index % 2 == 0 else (160, 240)
        Image.new("RGB", size, color).save(stream, "PNG")
        raw = stream.getvalue()
        assets[library.asset_reference(raw, "png")] = raw
    refs = tuple(assets)
    captions = tuple(f"Synthetic progress item {n + 1}" for n in range(6))
    block = approve_all_assets(ResolvedBlock(
        "improvements", "This month", asset_hashes=refs,
        asset_captions=captions, photos_per_page=2))
    draft = ReportDraft(
        profile, period, "Synthetic Reviewer",
        (SectionSpec("activity", "2", "Monthly Activity", (
            BlockSpec("activity_summary", "rich_text", True),
            BlockSpec("improvements", "image_grid"))),),
        (ResolvedBlock("activity_summary", "This month", text=MANUAL), block),
        synthetic=True,
    )
    # The ordinary revision-bound move collects delivered caption and density
    # before committing. Approval is explicit for this synthetic fixture.
    edited = ("Corrected first progress caption", *captions[1:])
    identity = photo_order_identity(draft, block, scope="editor", cycle="move")
    moved = move_photo(
        draft, block, photo_move_request(identity, block, 0, 1),
        edited, density, scope="editor", cycle="move")
    order = (1, 0, 2, 3, 4, 5)
    assert moved.asset_hashes == tuple(refs[n] for n in order)
    assert moved.asset_captions == tuple(edited[n] for n in order)
    assert moved.photos_per_page == density
    moved = approve_all_assets(moved)
    updated = replace(draft, blocks=(draft.blocks[0], moved))
    library.save_snapshot(updated, expected_revision=0,
                          assets=tuple(assets.items()))
    reopened = library.load_snapshot(profile.contract, profile.key, period).draft
    assert reopened == updated
    assert all(library.read_asset(profile.contract, profile.key, ref) == raw
               for ref, raw in assets.items())
    word_raw = assemble_docx(
        reopened, acknowledged_fingerprint=reopened.fingerprint,
        asset_loader=lambda ref: library.read_asset(profile.contract, profile.key, ref))
    word = Document(BytesIO(word_raw))
    assert MANUAL in [p.text for p in word.paragraphs]
    expected = [frozenset(order[n:n + density]) for n in range(0, 6, density)]
    seen = []
    for shape in word.inline_shapes:
        rid = shape._inline.graphic.graphicData.pic.blipFill.blip.embed
        markers = _markers(word.part.related_parts[rid].blob)
        if markers:
            seen.append(markers)
    assert seen == expected
    # Every expected photo occurs in exactly one grid, no hidden duplicates.
    assert sorted(n for group in seen for n in group) == list(range(6))

    path = tmp_path / "progress.docx"
    path.write_bytes(rendering_docx(word_raw))
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    pdf_raw = Path(pdf_converter.convert_to_pdf(path)).read_bytes()
    with fitz.open(stream=pdf_raw, filetype="pdf") as pdf:
        assert MANUAL in " ".join(" ".join(p.get_text().split()) for p in pdf)
        rendered_groups = []
        for page in pdf:
            for info in page.get_image_info(xrefs=True):
                if not info["xref"]:
                    continue
                markers = _markers(pdf.extract_image(info["xref"])["image"])
                if markers:
                    assert page.rect.contains(fitz.Rect(info["bbox"]))
                    rendered_groups.append(markers)
        assert rendered_groups == expected
        assert sorted(n for group in rendered_groups for n in group) == list(range(6))
