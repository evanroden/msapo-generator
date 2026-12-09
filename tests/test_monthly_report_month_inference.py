import pytest

from app.monthly_report_month_inference import infer_period, periods_in_name


@pytest.mark.parametrize("name,expected", [
    ("Nov26 invoices.pdf", {(2026, 11)}),
    ("service_11-2026.xlsx", {(2026, 11)}),
    ("November 2026 report.docx", {(2026, 11)}),
    ("2026-11 log.csv", {(2026, 11)}),
    ("Sept_2026.pdf", {(2026, 9)}),
    ("invoice 4411.pdf", set()),
    ("scan 12345.pdf", set()),
])
def test_names(name, expected):
    assert periods_in_name(name) == expected


def test_all_files_agree():
    assert infer_period([("a Nov26.pdf", ""), ("b.pdf", "Service date November 5, 2026")]) == (2026, 11)


def test_disagreement_or_unknown_sets_nothing():
    assert infer_period([("a Nov26.pdf", ""), ("b Oct26.pdf", "")]) is None
    assert infer_period([("a Nov26.pdf", ""), ("b.pdf", "no dates")]) is None
    assert infer_period([("a.pdf", "October 2026 and November 2026")]) is None
    assert infer_period([]) is None


def _selector_app():
    import streamlit as st
    from app.monthly_report_model import ReportPeriod
    from app.monthly_report_setup import month_selector
    def field(name, default):
        st.session_state.setdefault(name, default)
        return name
    period = month_selector(field, "report", ReportPeriod(2026, 12))
    st.write(f"{period.year}-{period.month}")


def test_month_selector_applies_inference_until_touched():
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_function(_selector_app).run()
    assert app.markdown[0].value == "2026-12"
    app.session_state["report_month_number_inferred"] = (2026, 11)
    app.run()
    assert app.markdown[0].value == "2026-11"
    app.selectbox[0].set_value((2026, 10)).run()
    assert app.markdown[0].value == "2026-10"
    app.session_state["report_month_number_inferred"] = (2026, 8)
    app.run()
    assert app.markdown[0].value == "2026-10"
