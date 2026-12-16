"""Reviewed source coverage reaches the built-in design without guessing totals."""
from dataclasses import replace
from io import BytesIO

import pytest
from docx import Document

from app import monthly_report_master_tables as masters
from app import monthly_report_work_order_review_flow as flow
from app.monthly_report_model import ReportTable
from app.monthly_report_rolling_workflow import check_binding, remove, validate_receipt
from test_monthly_report_rolling_workflow import apply_grid, prepared
from tests.conftest import requires_libreoffice


def _generic(monkeypatch, tmp_path, *, source="This month", tables=()):
    draft, content, bundle, raw, _, _ = prepared(tmp_path, monkeypatch)
    monkeypatch.setattr(masters, "for_profile", lambda profile: ())
    block = next(item for item in draft.blocks if item.key == "work_orders")
    draft = replace(draft, blocks=(replace(block, source=source, extra_tables=tables),))
    return draft, content, bundle, raw


def test_reviewed_generic_counts_preserve_unknowns_reload_and_undo(monkeypatch, tmp_path):
    from app import monthly_report_library as library

    draft, content, bundle, _ = _generic(monkeypatch, tmp_path)
    result = apply_grid(draft, bundle)
    grids = result.blocks[0].extra_tables
    assert [grid.columns[0] for grid in grids] == ["PM Received", "Non-PM Received", "PM Closed", "Non-PM Closed"]
    assert grids[1].rows[0][-2:] == ("1", "0")
    assert grids[3].rows[0][-2:] == ("0", "1")
    assert all(value == "" for table in (grids[0], grids[2]) for row in table.rows for value in row[1:])
    assert all(value == "" for table in grids for value in table.rows[1][1:])
    assert check_binding(result) is None
    saved = flow.saved_bundle(result, content.source.id, "workorders")
    assert len(saved["grid_receipt"]["created_refs"]) == 4
    assert apply_grid(result, saved) == result

    library.save_profile(result.profile, expected_revision=0, actor="Synthetic reviewer", confirmed=True)
    library.save_snapshot(result, expected_revision=0)
    reopened = library.load_snapshot(result.profile.contract, result.profile.key, result.period).draft
    assert reopened == result and check_binding(reopened) is None
    kept = replace(reopened.blocks[0], text="Synthetic human note stays.")
    edited = replace(reopened, blocks=(kept,))
    undone = remove(edited, saved, expected_revision=flow.revision(saved),
                    expected_block=kept.fingerprint, confirmed=True)
    assert undone.blocks[0].text == kept.text and undone.blocks[0].extra_tables == ()


def test_omission_and_existing_tables_require_explicit_choice(monkeypatch, tmp_path):
    draft, _, bundle, _ = _generic(monkeypatch, tmp_path, source="Omit")
    with pytest.raises(ValueError, match="Include the Work Orders"):
        apply_grid(draft, bundle)
    result = apply_grid(draft, bundle, include_omitted=True)
    assert result.blocks[0].source == "This month" and len(result.blocks[0].extra_tables) == 4
    existing = ReportTable(("Manual column",), (("Human entry",),), "manual:existing")
    draft, _, bundle, _ = _generic(monkeypatch, tmp_path / "other", tables=(existing,))
    with pytest.raises(ValueError, match="Existing work-order tables"):
        apply_grid(draft, bundle)
    assert draft.blocks[0].extra_tables == (existing,)


def test_review_action_can_explicitly_include_omitted_grid(monkeypatch, tmp_path):
    from datetime import date
    from app import monthly_report_work_order_review_ui as ui

    draft, content, bundle, _ = _generic(monkeypatch, tmp_path, source="Omit")
    monkeypatch.setattr(ui, "_coverage_as_of", lambda: date(2027, 2, 1))
    request = {"scope": flow.scope(draft), "source": content.source.fingerprint,
               "kind": "workorders", "expected": flow.revision(bundle),
               "action": "publish_grid", "group": 0, "block": draft.blocks[0].fingerprint,
               "values": {"non_pm_received": True, "non_pm_closed": True,
                          "confirmed": True, "include_omitted": True}}
    result = ui.apply_request(draft, content, request)
    assert result.blocks[0].source == "This month" and len(result.blocks[0].extra_tables) == 4
    assert check_binding(result) is None


def test_reviewed_apply_creates_missing_legacy_block(monkeypatch, tmp_path):
    from datetime import date
    from app.monthly_report_model import ResolvedBlock
    from app.monthly_report_rolling_workflow import publish

    draft, _, bundle, _ = _generic(monkeypatch, tmp_path)
    draft = replace(draft, blocks=())
    expected = ResolvedBlock("work_orders", "This month").fingerprint
    result = publish(draft, bundle, expected_revision=flow.revision(bundle), expected_block=expected,
                     group_index=0, metrics=("non_pm_received",), confirmed=True,
                     as_of=date(2027, 2, 1))
    assert len(result.blocks) == 1 and result.blocks[0].key == "work_orders"
    assert len(result.blocks[0].extra_tables) == 4 and check_binding(result) is None


def test_unconfirmed_coverage_and_edited_removal_never_guess_or_discard(monkeypatch, tmp_path):
    draft, content, bundle, _ = _generic(monkeypatch, tmp_path)
    revoked = flow.revoke_coverage(draft, bundle, site="north", table_number=1)
    no_coverage = flow.store_bundle(draft, revoked, expected_revision=flow.revision(bundle))
    with pytest.raises(ValueError, match="coverage"):
        apply_grid(no_coverage, revoked)
    assert not no_coverage.blocks[0].extra_tables

    accepted = apply_grid(draft, bundle)
    saved = flow.saved_bundle(accepted, content.source.id, "workorders")
    block = accepted.blocks[0]
    altered = replace(block.extra_tables[0], rows=(("Example North", *("7",) * 12),
                                                   block.extra_tables[0].rows[1]))
    block = replace(block, extra_tables=(altered, *block.extra_tables[1:]))
    edited = replace(accepted, blocks=(block,))
    assert check_binding(edited)
    with pytest.raises(ValueError, match="edited"):
        remove(edited, saved, expected_revision=flow.revision(saved),
               expected_block=block.fingerprint, confirmed=True)
    retained = remove(edited, saved, expected_revision=flow.revision(saved),
                      expected_block=block.fingerprint, confirmed=True, keep_manual=True)
    assert retained.blocks[0].extra_tables == block.extra_tables


def test_scope_and_approval_still_gate_generic_grid(monkeypatch, tmp_path):
    draft, content, bundle, _ = _generic(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="Confirm"):
        apply_grid(draft, bundle, confirmed=False)
    disabled = replace(draft, sections=tuple(replace(s, included=False) if s.key == "activity" else s
                                              for s in draft.sections))
    with pytest.raises(ValueError, match="Include the Work Orders"):
        apply_grid(disabled, bundle)
    result = apply_grid(draft, bundle)
    changed = replace(result, profile=replace(result.profile, template="different-design"))
    assert check_binding(changed)
    receipt = flow.saved_bundle(result, content.source.id, "workorders")["grid_receipt"]
    with pytest.raises(ValueError, match="Invalid"):
        validate_receipt({**receipt, "created_refs": [["unhashable"]] * 4})


def test_generic_word_and_section_preview_preserve_grid_cells(monkeypatch, tmp_path):
    from app.monthly_report_docx import _build_docx
    from app.monthly_report_preview import section_preview_docx

    draft, _, bundle, _ = _generic(monkeypatch, tmp_path)
    result = apply_grid(draft, bundle)
    for raw in (_build_docx(result), section_preview_docx(result, "activity")):
        document = Document(BytesIO(raw))
        tables = [table for table in document.tables
                  if table.rows and table.rows[0].cells[0].text in
                  {"PM Received", "Non-PM Received", "PM Closed", "Non-PM Closed"}]
        assert len(tables) == 4
        received = next(table for table in tables if table.rows[0].cells[0].text == "Non-PM Received")
        assert [cell.text for cell in received.rows[1].cells[-2:]] == ["1", "0"]
        assert all(cell.text == "" for cell in received.rows[2].cells[1:])


@requires_libreoffice
def test_generic_pdf_and_preview_show_same_unclipped_grid(monkeypatch, tmp_path):
    import pymupdf as fitz
    from app import pdf_converter
    from app.monthly_report_docx import _build_docx
    from app.monthly_report_preview import section_preview_docx

    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    draft, _, bundle, _ = _generic(monkeypatch, tmp_path)
    result = apply_grid(draft, bundle)
    layouts = []
    for label, raw in (("full", _build_docx(result)),
                       ("preview", section_preview_docx(result, "activity"))):
        word = tmp_path / (label + ".docx")
        word.write_bytes(raw)
        path = pdf_converter.convert_to_pdf(word)
        with fitz.open(path) as pdf:
            found = []
            for page in pdf:
                for table in page.find_tables().tables:
                    cells = table.extract()
                    if cells and cells[0] and cells[0][0] and "Received" in cells[0][0]:
                        assert table.bbox[0] >= 0 and table.bbox[2] <= page.rect.width
                        found.append((cells[0][0], tuple(table.bbox)))
            assert len(found) == 2
            layouts.append(found)
    for left, right in zip(*layouts):
        assert left[0] == right[0]
        assert all(abs(a - b) < 1 for a, b in zip(left[1], right[1]))


@requires_libreoffice
def test_reviewed_generic_grid_reaches_actual_word_and_pdf(monkeypatch, tmp_path):
    import pymupdf as fitz
    from app.monthly_report_checks import preflight
    from app.monthly_report_docx import generate_report
    from app.monthly_report_source_scope import correct_scope

    draft, content, _, _ = _generic(monkeypatch, tmp_path)
    source = correct_scope(content.source, draft.profile, ("north", "south"))
    content = replace(content, source=source)
    activity = next(section for section in draft.sections if section.key == "activity")
    work = next(spec for spec in activity.blocks if spec.key == "work_orders")
    draft = replace(draft, sections=(replace(activity, blocks=(work,)),),
                    sources=(source,), source_row_reviews=())
    bundle = flow.prepare_bundle(draft, content)
    bundle = flow.confirm_coverage(draft, bundle, table_number=1, site="north",
        start_month="2026-12", end_month="2027-01",
        evidence="Synthetic export coverage and event dates checked", confirmed=True)
    draft = flow.store_bundle(draft, bundle)
    result = apply_grid(draft, bundle)
    assert not [item.message for item in preflight(result) if item.blocking]
    package = generate_report(result, acknowledged_fingerprint=result.fingerprint)
    assert package.pdf and not package.pdf_error
    document = Document(BytesIO(package.docx))
    assert len(document.tables) == 4
    with fitz.open(stream=package.pdf, filetype="pdf") as pdf:
        text = "\n".join(page.get_text() for page in pdf)
        assert all(label in text for label in ("PM Received", "Non-PM Received", "PM Closed", "Non-PM Closed"))
        assert "Example North" in text and "Example South" in text
