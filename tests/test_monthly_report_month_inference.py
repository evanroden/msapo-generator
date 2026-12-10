import pytest

from app.monthly_report_month_inference import infer_period, periods_in_name


@pytest.mark.parametrize("name,expected", [
    ("Service - Nov-14-2026.pdf", {(2026, 11)}),
    ("Nov-03-2026.pdf", {(2026, 11)}),
    ("November 15, 2026.pdf", {(2026, 11)}),
    ("Nov 30 2026 invoice.pdf", {(2026, 11)}),
    ("Inspection June 1st, 2026.pdf", {(2026, 6)}),
    ("2026-11-14.pdf", {(2026, 11)}),
    ("Nov-31-2026.pdf", set()),
    ("Nov-14-2026 vs Oct26.pdf", {(2026, 10), (2026, 11)}),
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


def test_month_selector_never_retargets_report_from_queued_inference():
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_function(_selector_app).run()
    assert app.markdown[0].value == "2026-12"
    app.session_state["report_month_number_inferred"] = (2026, 11)
    app.run()
    assert app.markdown[0].value == "2026-12"
    app.selectbox[0].set_value((2026, 10)).run()
    assert app.markdown[0].value == "2026-10"
    app.session_state["report_month_number_inferred"] = (2026, 8)
    app.run()
    assert app.markdown[0].value == "2026-10"


def test_scanned_sources_with_full_named_dates_do_not_disagree():
    assert infer_period([("Vendor Nov-03-2026.pdf", ""),
                         ("Inspection November 15, 2026.pdf", "")]) == (2026, 11)


def _source_reader_app():
    import streamlit as st
    from app.monthly_report_model import ReportPeriod, synthetic_profiles
    from app.monthly_report_setup import month_selector
    from app.monthly_report_upload_ui import render_uploads

    def field(name, default):
        st.session_state.setdefault(name, default)
        return name

    period = month_selector(field, "report", ReportPeriod(2026, 10))
    render_uploads(synthetic_profiles()[0], period, f"reader_{period.key}", field)


@pytest.mark.parametrize("month", [9, 10], ids=["restored-september", "default-october"])
def test_reading_source_preserves_open_report_period_and_receipt(monkeypatch, tmp_path, month):
    from hashlib import sha256

    from streamlit.testing.v1 import AppTest
    from test_monthly_report_sources import pdf_bytes

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    app = AppTest.from_function(_source_reader_app, default_timeout=30).run()
    assert not app.exception
    if month == 9:
        # Match the plain period key written by report restoration.
        app.session_state["report_month_number"] = month
        app.run()
    label = "September 2026" if month == 9 else "October 2026"
    key = f"reader_2026-{month:02d}_evidence"
    raw = pdf_bytes(1)
    app.file_uploader[0].upload("Inspection Nov-14-2026.pdf", raw, "application/pdf").run()
    next(w for w in app.button if w.label == "Read monthly files").click().run()
    for _ in range(2):
        assert not app.exception
        assert app.selectbox(key="report_period").value == (2026, month)
        assert any("November 2026" in w.value and label in w.value for w in app.info)
        assert any(w.value.startswith("Accepted: Inspection") for w in app.success)
        assert [c.source.sha256 for c in app.session_state[key]] == [sha256(raw).hexdigest()]
        assert "reader_2026-11_evidence" not in app.session_state
        app.run()
