def test_training_table_cells_with_dates_fill_the_source_date():
    from datetime import date
    from app.monthly_report_model import ReportPeriod
    from app.monthly_report_source_details import body_dates
    table = "Topic\tDate\tAttendees\nLockout tagout\t11/12\t8\nBoiler safety\tNov 19, 2026\t6\nHeadcount 11/30 of 40"
    found = body_dates(table, ReportPeriod(2026, 11))
    assert {date(2026, 11, 12), date(2026, 11, 19)} <= found
