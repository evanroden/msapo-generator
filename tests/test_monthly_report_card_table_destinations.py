"""Section cards keep seeded table destinations so the Continue feed can see them (#1267)."""
from pathlib import Path

from streamlit.testing.v1 import AppTest

from app.monthly_report_section_ui import accepted_thermal_capacity_tables


SCRIPT = '''
import streamlit as st
from pathlib import Path
from app.monthly_report_import import ImportItem
from app.monthly_report_sections import ImportSection
from app.monthly_report_section_ui import _section_card
from app.monthly_report_ui import _field
from app.monthly_report_model import ReportPeriod

items = (ImportItem("cap_table", "table", "word/document.xml", 1, 1, "scorecards",
                    suggested_slot="thermal_capacity",
                    rows=(("Facility", "Service", "Value"),
                          ("Synthetic Site", "Heating", "12"))),)
section = ImportSection("scorecards", "Monthly Scorecards", items)
plans = st.session_state.setdefault("plans", {})
if "scorecards" not in plans:
    # The automatic starting-report seed maps scorecards tables to the
    # thermal capacity slot; the card must not drop that mapping.
    plans["scorecards"] = {"key": "scorecards", "action": "Keep and review",
                           "approved": False, "selected": [],
                           "destinations": {"cap_table": "thermal_capacity"},
                           "automatic": False}
_section_card(section, Path("synthetic.docx"), None, ReportPeriod(2026, 9),
              "report_card_dest", _field, plans, True)
'''


def test_card_review_preserves_thermal_capacity_table_destination(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    app = AppTest.from_string(SCRIPT, default_timeout=20).run()
    assert not app.exception
    plan = app.session_state["plans"]["scorecards"]
    assert "cap_table" in plan["tables"]
    assert plan["destinations"].get("cap_table") == "thermal_capacity"
    # The same production extraction the import-review Continue handler runs.
    found = accepted_thermal_capacity_tables(app.session_state["plans"])
    assert [item_id for item_id, _ in found] == ["cap_table"]


def test_newly_included_table_falls_back_to_suggested_slot(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    script = SCRIPT.replace('"destinations": {"cap_table": "thermal_capacity"},', '"destinations": {},')
    app = AppTest.from_string(script, default_timeout=20).run()
    assert not app.exception
    plan = app.session_state["plans"]["scorecards"]
    assert plan["destinations"].get("cap_table") == "thermal_capacity"
    found = accepted_thermal_capacity_tables(app.session_state["plans"])
    assert [item_id for item_id, _ in found] == ["cap_table"]


def test_omitted_section_keeps_dormant_tables_out_of_the_feed(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    script = SCRIPT.replace('"action": "Keep and review"', '"action": "Leave this section out"')
    app = AppTest.from_string(script, default_timeout=20).run()
    assert not app.exception
    plan = app.session_state["plans"]["scorecards"]
    # Leaving the section out keeps its reviewed table and destination dormant
    # for a later restore, but the Continue feed must not consume them.
    assert plan["omit"]
    assert plan["destinations"].get("cap_table") == "thermal_capacity"
    assert accepted_thermal_capacity_tables(app.session_state["plans"]) == ()


def test_unselected_table_never_feeds_even_with_a_thermal_destination():
    # A table whose destination survived while it is not explicitly selected
    # is a deliberate exclusion, not a feed candidate.
    plans = {"scorecards": {"key": "scorecards", "omit": False,
                            "selected": [],
                            "tables": {"cap_table": object()},
                            "destinations": {"cap_table": "thermal_capacity"}}}
    assert accepted_thermal_capacity_tables(plans) == ()
