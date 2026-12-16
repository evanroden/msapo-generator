from app.monthly_report_streamed_upload import upload_progress_text


def test_percent_while_preparing_received_file_then_reading_line():
    assert upload_progress_text("a.pdf", 50, 200) == "Preparing a.pdf: 25%"
    assert upload_progress_text("a.pdf", 199, 200) == "Preparing a.pdf: 99%"
    assert upload_progress_text("a.pdf", 200, 200) == "Reading a.pdf…"
    assert upload_progress_text("a.pdf", 10, None) == "Reading a.pdf…"


def test_no_byte_counts_or_limits_in_the_line():
    for copied in (0, 1234567, 99999999):
        text = upload_progress_text("scan.pdf", copied, 100000000)
        assert "bytes" not in text and "MB" not in text and "limit" not in text.lower()


def test_partial_email_is_a_failure_without_double_counting_a_rejected_original():
    from app.monthly_report_streamed_upload import upload_failures, upload_notice
    rejected = 'Not read: broken.pdf. The PDF is damaged.'
    attachment = 'Not read: attachment.bin (attachment 1 of example.eml). Unsupported attachment.'
    receipts = (('broken.pdf', 'rejected', rejected),
                ('example.eml', 'accepted', 'Accepted: example.eml.'))
    failures = upload_failures((rejected, attachment), receipts)
    assert failures == (rejected, attachment)
    assert 'separate file' in upload_notice(attachment)
    assert upload_notice(rejected) == rejected
