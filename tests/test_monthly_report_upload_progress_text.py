from app.monthly_report_streamed_upload import upload_progress_text


def test_percent_while_uploading_then_reading_line():
    assert upload_progress_text("a.pdf", 50, 200) == "Uploading a.pdf: 25%"
    assert upload_progress_text("a.pdf", 199, 200) == "Uploading a.pdf: 99%"
    assert upload_progress_text("a.pdf", 200, 200) == "Reading a.pdf…"
    assert upload_progress_text("a.pdf", 10, None) == "Reading a.pdf…"


def test_no_byte_counts_or_limits_in_the_line():
    for copied in (0, 1234567, 99999999):
        text = upload_progress_text("scan.pdf", copied, 100000000)
        assert "bytes" not in text and "MB" not in text and "limit" not in text.lower()
