"""B08: an open or cancelled blank RFI editor must not become a final row."""
from dataclasses import replace
from io import BytesIO

from docx import Document
import pymupdf as fitz

from app.monthly_report_docx import generate_report
from tests.conftest import requires_libreoffice
from test_monthly_report_rfi_ui import (
    add_request, block, field, press, type_into, workspace,
)


@requires_libreoffice
def test_cancelled_blank_rfi_editor_does_not_export_a_phantom_row():
    app = workspace()
    add_request(app)
    type_into(app, "Facility", "Synthetic facility")
    type_into(app, "Requested item", "Confirm synthetic control sequence.")
    type_into(app, "Status — other status", "Pending synthetic response")
    press(app, "Close editing")
    before = app.session_state["draft"]
    expected = ("Synthetic facility", "Confirm synthetic control sequence.",
                "Pending synthetic response")
    assert block(app).rows == (expected,)

    # Exercise a blank editor through an ordinary rerun, cancellation, and
    # a second Add. None may create a new row or erase the recorded request.
    for _ in range(2):
        add_request(app)
        assert field(app, "Requested item").value == ""
        app.run()
        assert not app.exception and app.session_state["draft"] == before
        press(app, "Close editing")
        assert app.session_state["draft"] == before

    # Isolate the real RFI appendix in the synthetic final package. Only the
    # inclusion/section selection changes here, not the editor's row data.
    current = app.session_state["draft"]
    section = next(s for s in current.sections if s.key == "rfi")
    draft = replace(current, sections=(replace(section, included=True),),
                    blocks=(block(app),))
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.fingerprint == draft.fingerprint
    assert package.pdf, package.pdf_error

    headings = ("Facility", "Requested item", "Status")
    document = Document(BytesIO(package.docx))
    tables = [
        table for table in document.tables
        if table.rows and tuple(cell.text for cell in table.rows[0].cells) == headings
    ]
    assert len(tables) == 1
    assert [tuple(cell.text for cell in row.cells) for row in tables[0].rows] == [
        headings, expected,
    ]
    with fitz.open(stream=package.pdf, filetype="pdf") as pdf:
        text = "\n".join(page.get_text() for page in pdf)
    for value in expected:
        assert text.count(value) == 1
    assert app.session_state["draft"] == before
