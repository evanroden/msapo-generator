"""Test helpers for the single Reporting month control."""


def set_period(app, month=None, year=None):
    box = app.selectbox("report_period")
    current_year, current_month = box.value
    return box.set_value((year or current_year, month or current_month))


def period_value(app):
    year, month = app.selectbox("report_period").value
    return year, month
