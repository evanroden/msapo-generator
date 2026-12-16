"""Pages with only glyph junk or footer text are blank; real short pages are not (#1245)."""
import pytest

from app.monthly_report_content_policy import page_status, source_page_status
from app.monthly_report_model import ReportSource


@pytest.mark.parametrize("text", ["", "fi fi", "\ufb01 \ufb01", "Page 3 of 7", "fi\nPage 2 / 5\nfl"])
def test_junk_and_footer_only_pages_are_blank(text):
    assert page_status(text)[0] == "blank"


def test_unreadable_page_still_needs_review():
    assert page_status("fi fi", unreadable=True)[0] == "review"


def test_notes_with_signature_block_stay_includable():
    text = "Boiler inspection complete. Repair finding: gasket replaced. Signed by: A. Tech"
    assert page_status(text)[0] == "technical"


def test_true_signature_only_page_is_signature():
    assert page_status("Signature: ____ Authorized by: ____ Date: ____")[0] == "signature"


def test_legal_only_page_is_legal():
    assert page_status("Terms and conditions. Limitation of liability applies. Governing law.")[0] == "legal"


def test_short_real_text_is_not_blank():
    assert page_status("Boiler OK")[0] != "blank"


@pytest.mark.parametrize("text", ["pH 7.4", "OK", "pH 7.4 kW 12 Fe 3 Cu 2", "Fe 3"])
def test_short_readings_with_one_or_two_letter_labels_are_not_blank(text):
    assert page_status(text)[0] != "blank"


@pytest.mark.parametrize("text", ["12.5 35.2\n100.1 25.6", "Page 2 of 4\n73 81", "fi 123 456"])
def test_numeric_only_content_is_reviewable_not_blank(text):
    source = ReportSource("synthetic", "synthetic.pdf", "a" * 64, ".pdf", page_texts=(text,))
    kind, reason = source_page_status(source, 1)
    assert kind == "review"
    assert "numbers" in reason.lower()
