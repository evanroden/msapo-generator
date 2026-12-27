"""Unresolved additional content must stop at the public import boundaries."""

from contextlib import contextmanager
from copy import deepcopy
from io import BytesIO

from docx import Document
from docx.shared import Inches
from PIL import Image
import pytest

from app.monthly_report_import import inspect_docx
from app.monthly_report_model import synthetic_profiles
from app.monthly_report_sections import build_section_import, section_reviews
from app.monthly_report_start_import import (
    analyze_starting_report, automatic_section_plans, build_starting_import,
)
from test_monthly_report_start_import import PERIOD, report_file


BUILDERS = (build_section_import, build_starting_import)
KNOWN_TEXT = "September 2026 inspected the synthetic main pump."
OTHER_TEXT = "September 2026 checked the synthetic auxiliary pump."


def source_file(tmp_path, *, foreign=False, contact=False):
    north, south = synthetic_profiles()[1].facilities
    path = report_file(tmp_path, title=south.title if foreign else north.title,
                       activity=(KNOWN_TEXT,), contact=contact, table=foreign)
    document = Document(path)
    document.add_heading("14 EXTRA SOURCE MATERIAL", 1)
    document.add_paragraph(OTHER_TEXT)
    data = BytesIO()
    Image.new("RGB", (400, 300), "navy").save(data, "PNG")
    document.add_picture(BytesIO(data.getvalue()), width=Inches(4))
    document.save(path)
    inspection = inspect_docx(path)
    sections = {section.key: section for section in section_reviews(inspection)}
    known = next(item for item in sections["activity"].items if item.text == KNOWN_TEXT)
    text = next(item for item in sections["other"].items if item.text == OTHER_TEXT)
    picture = next(item for item in sections["other"].items if item.kind == "image")
    return path, inspection, known, text, picture


@contextmanager
def unchanged_source_and_plans(path, plans):
    original, before = path.read_bytes(), deepcopy(plans)
    try:
        yield
    finally:
        assert path.read_bytes() == original
        assert plans == before


@pytest.mark.parametrize("builder", BUILDERS, ids=("section", "starting"))
@pytest.mark.parametrize("target", ("", "other", "unknown-section"),
                         ids=("blank", "legacy-other", "unknown"))
@pytest.mark.parametrize("kind", ("text", "image"))
def test_contributing_other_requires_a_real_report_section(tmp_path, builder, target, kind):
    path, inspection, _, text, picture = source_file(tmp_path)
    item = text if kind == "text" else picture
    plans = [{"key": "other", "target": target, "approved": True, "selected": [item.id]}]
    with unchanged_source_and_plans(path, plans):
        with pytest.raises(ValueError, match="Choose a report section"):
            builder(path, inspection, plans)


@pytest.mark.parametrize("builder", BUILDERS, ids=("section", "starting"))
def test_item_mapping_cannot_bypass_missing_other_section_destination(tmp_path, builder):
    path, inspection, _, text, _ = source_file(tmp_path)
    plans = [{"key": "other", "target": "", "approved": True,
              "selected": [text.id], "destinations": {text.id: "activity_summary"}}]
    with unchanged_source_and_plans(path, plans):
        with pytest.raises(ValueError, match="Choose a report section"):
            builder(path, inspection, plans)


@pytest.mark.parametrize("builder", BUILDERS, ids=("section", "starting"))
@pytest.mark.parametrize(("target", "slot"),
                         (("organization", "org_chart"),))
def test_chosen_other_destination_keeps_text_picture_and_source_references(tmp_path, builder, target, slot):
    path, inspection, _, text, picture = source_file(tmp_path)
    plans = [{"key": "other", "target": target, "approved": True,
              "selected": [text.id, picture.id]}]
    with unchanged_source_and_plans(path, plans):
        mapped, mappings = builder(path, inspection, plans)
    assert len(mapped.blocks) == 1
    block = mapped.blocks[0]
    assert block.key == slot and block.text == OTHER_TEXT
    assert len(block.asset_hashes) == 1 and dict(mapped.assets)[block.asset_hashes[0]]
    assert {mapping.item_id for mapping in mappings} == {text.id, picture.id}
    assert {mapping.slot for mapping in mappings} == {slot}
    assert set(block.references) == {
        f"docx:{inspection.sha256}:{text.id}", f"docx:{inspection.sha256}:{picture.id}",
    }


@pytest.mark.parametrize("builder", BUILDERS, ids=("section", "starting"))
@pytest.mark.parametrize("target", ("activity", "scorecards"))
def test_chosen_monthly_other_destination_populates_nothing(tmp_path, builder, target):
    # Monthly destinations start fresh: routed Other content never
    # populates a monthly block, even when explicitly chosen. The
    # mapping still records the choice so the section is included
    # (starting fresh) rather than inferred omitted.
    path, inspection, _, text, picture = source_file(tmp_path)
    plans = [{"key": "other", "target": target, "approved": True,
              "selected": [text.id, picture.id]}]
    with unchanged_source_and_plans(path, plans):
        mapped, mappings = builder(path, inspection, plans)
    assert len(mapped.blocks) == 1
    block = mapped.blocks[0]
    assert block.key in ("activity_summary", "utility_analysis")
    assert not block.text and not block.rows and not block.extra_tables
    assert not block.asset_hashes and not block.org_nodes
    assert {mapping.item_id for mapping in mappings} == {text.id, picture.id}
    assert not mapped.assets


@pytest.mark.parametrize("builder", BUILDERS, ids=("section", "starting"))
@pytest.mark.parametrize(("target", "slot"), (("training", "training_summary"), ("issues", "equipment_issues")))
def test_chosen_appendix_destination_keeps_its_empty_grid_and_mapping(tmp_path, builder, target, slot):
    # The empty covered-equipment grid must not hide the choice that placed it.
    columns = ("Facility", "Asset ID", "Condition")
    path, _, _, _, _ = source_file(tmp_path)
    document = Document(path)
    table = document.add_table(rows=2, cols=3)
    for row, values in zip(table.rows, (columns, ("Demo North", "X-01", "Synthetic condition"))):
        for cell, value in zip(row.cells, values):
            cell.text = value
    document.save(path)
    inspection = inspect_docx(path)
    chosen = [item for item in next(section for section in section_reviews(inspection) if section.key == "other").items
              if item.kind in ("text", "table")]
    assert {item.kind for item in chosen} == {"text", "table"}
    plans = [{"key": "other", "target": target, "approved": True, "selected": [item.id for item in chosen]}]
    with unchanged_source_and_plans(path, plans):
        mapped, mappings = builder(path, inspection, plans)
    block, = mapped.blocks
    assert block.key == slot and not block.text
    assert [(grid.columns, grid.rows) for grid in block.extra_tables] == [(columns, ())]
    assert [(mapping.item_id, mapping.slot) for mapping in mappings] == [(item.id, slot) for item in chosen]
    assert set(block.references) == {f"docx:{inspection.sha256}:{item.id}" for item in chosen}


@pytest.mark.parametrize("builder", BUILDERS, ids=("section", "starting"))
def test_omitted_other_does_not_require_destination_or_leak_retained_selections(tmp_path, builder):
    path, inspection, known, text, picture = source_file(tmp_path, contact=True)
    contact = next(item for section in section_reviews(inspection)
                   if section.key == "organization" for item in section.items if item.kind == "table")
    plans = [{"key": "organization", "target": "organization", "approved": True, "selected": [contact.id]},
             {"key": "activity", "target": "activity", "approved": True, "selected": [known.id]},
             {"key": "other", "target": "other", "approved": True, "omit": True,
              "selected": [text.id, picture.id]}]
    with unchanged_source_and_plans(path, plans):
        mapped, mappings = builder(path, inspection, plans)
    # The standing contact table lands; omitted Other content and monthly
    # activity text populate nothing.
    assert [block.key for block in mapped.blocks] == ["contact_matrix"]
    assert any("Synthetic Contact" in cell for table in mapped.blocks[0].extra_tables
               for row in table.rows for cell in row)
    assert not mapped.assets
    assert {mapping.item_id for mapping in mappings} == {contact.id}


@pytest.mark.parametrize("builder", BUILDERS, ids=("section", "starting"))
def test_empty_other_plan_does_not_block_an_unrelated_valid_contribution(tmp_path, builder):
    path, inspection, known, _, _ = source_file(tmp_path, contact=True)
    contact = next(item for section in section_reviews(inspection)
                   if section.key == "organization" for item in section.items if item.kind == "table")
    plans = [{"key": "organization", "target": "organization", "approved": True, "selected": [contact.id]},
             {"key": "activity", "target": "activity", "approved": True, "selected": [known.id]},
             {"key": "other", "target": "other", "approved": True, "selected": []}]
    with unchanged_source_and_plans(path, plans):
        mapped, mappings = builder(path, inspection, plans)
    assert [block.key for block in mapped.blocks] == ["contact_matrix"]
    assert {mapping.item_id for mapping in mappings} == {contact.id}
    assert not mapped.assets


def test_automatic_foreign_site_empty_other_remains_excluded(tmp_path):
    path, inspection, _, _, _ = source_file(tmp_path, foreign=True)
    profile = synthetic_profiles()[0]
    sites = synthetic_profiles()[1].facilities
    analysis = analyze_starting_report(inspection, profile, PERIOD, sites)
    assert analysis.site_relation == "other"
    plans = automatic_section_plans(inspection, analysis)
    other = plans["other"]
    assert other["approved"] and other["target"] == "other"
    assert not other["omit"] and not other["selected"]
    with unchanged_source_and_plans(path, plans):
        mapped, mappings = build_starting_import(path, inspection, plans.values())
    # The foreign work-order table is monthly and starts fresh; nothing
    # from the foreign report populates content.
    assert not any(table.rows for block in mapped.blocks for table in block.extra_tables)
    assert not any(block.text or block.rows or block.asset_hashes
                   or any(table.rows for table in block.extra_tables) for block in mapped.blocks)
    assert not mapped.assets
    other_ids = {item.id for section in section_reviews(inspection) if section.key == "other"
                 for item in section.items}
    assert not other_ids.intersection(mapping.item_id for mapping in mappings)
