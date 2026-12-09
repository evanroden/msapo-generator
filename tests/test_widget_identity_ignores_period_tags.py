"""Picking another month re-tags carried blocks; that must not remount their fields."""
from dataclasses import replace

import pytest

from app.monthly_report_model import BlockSpec, ResolvedBlock
from app.monthly_report_widget_identity import widget_references


def block(*refs):
    return ResolvedBlock("capital_renewal", "This month", rows=(("Pump", "High"),), references=tuple(refs))


@pytest.mark.parametrize("tag", ["report-period:2026-09", "report-origin:abc", "period-item:v1:eyJ4IjoxfQ=="])
def test_period_only_references_are_not_widget_identity(tag):
    assert widget_references(block("docx:a:1", tag)) == widget_references(block("docx:a:1"))


def test_source_references_still_change_identity():
    assert widget_references(block("docx:a:1")) != widget_references(block("docx:b:2"))


def test_row_card_key_is_stable_across_a_month_retag(monkeypatch):
    import streamlit as st
    from app import monthly_report_row_cards_ui as cards
    st.session_state.clear() if hasattr(st.session_state, "clear") else None
    monkeypatch.setattr("app.monthly_report_guided._rich_text_scope", lambda prefix: "scope")
    spec = BlockSpec("capital_renewal", "table", columns=("Item", "Priority"))
    base = block("docx:a:1")
    nov = replace(base, references=(*base.references, "report-period:2026-11"))
    dec = replace(base, references=(*base.references, "report-period:2026-12"))
    assert cards._table_key(spec, nov, "p") == cards._table_key(spec, dec, "p") == cards._table_key(spec, base, "p")
    other = replace(base, references=("docx:b:2",))
    assert cards._table_key(spec, other, "p") != cards._table_key(spec, base, "p")
