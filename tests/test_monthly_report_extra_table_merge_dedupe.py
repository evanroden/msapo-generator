"""A table merged from the same source item must be carried once (#1272).

An imported headerless continuation table can gain positional headings in
the draft. Merging the same source item again must not append the original
headerless copy beside it: the fold then renders the continuation twice.
Synthetic cells only; counts are asserted, never content.
"""
from dataclasses import replace

from app.monthly_report_model import ReportTable, ResolvedBlock, fold_continuation_tables
from app.monthly_report_setup import merge_blocks

REF_A, REF_B = "docx:sha:item-0001", "docx:sha:item-0002"


def _tables():
    header = ReportTable(("Facility", "Item", "Status"),
                         tuple((f"f{n}", f"i{n}", "s") for n in range(26)), REF_A)
    continuation = ReportTable((), tuple((f"f{n}", f"j{n}", "s") for n in range(22)), REF_B)
    return header, continuation


def test_same_source_table_is_not_appended_after_headings_were_added():
    header, continuation = _tables()
    headed = replace(continuation, columns=("", "", ""))
    existing = ResolvedBlock("rfi_matrix", "This month", extra_tables=(header, headed))
    incoming = ResolvedBlock("rfi_matrix", "Last month", extra_tables=(header, continuation))
    merged = merge_blocks(existing, incoming)
    assert [(len(t.columns), len(t.rows), t.reference) for t in merged.extra_tables] == [
        (3, 26, REF_A), (3, 22, REF_B)]


def test_identical_repeat_import_keeps_one_copy_and_fold_consumes_continuation():
    header, continuation = _tables()
    block = ResolvedBlock("rfi_matrix", "Last month", extra_tables=(header, continuation))
    merged = merge_blocks(merge_blocks(None, block), block)
    assert len(merged.extra_tables) == 2
    folded = fold_continuation_tables(merged.extra_tables)
    assert [len(t.rows) for t in folded] == [48]


def test_different_source_tables_are_still_appended():
    header, continuation = _tables()
    other = ReportTable(("Facility", "Item", "Status"), (("x", "y", "z"),), "docx:other:item-0001")
    existing = ResolvedBlock("rfi_matrix", "This month", extra_tables=(header,))
    merged = merge_blocks(existing, ResolvedBlock("rfi_matrix", "Last month", extra_tables=(continuation, other)))
    assert len(merged.extra_tables) == 3
