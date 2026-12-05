"""Build an invented two-site Starting Report for manual and automated QA.

The source deliberately resembles the monthly-report master: it has a cover,
native Word tables and all standing report material that the ordinary Starting
Report route should carry forward.  It is synthetic only; no production
contract, site, contact or pricing data is embedded in this fixture.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import sys

from docx import Document
from docx.shared import Inches
from PIL import Image, ImageDraw


CONTRACT = "Cedar Valley Facilities Contract"
NORTH = "Cedar Valley North Campus"
SOUTH = "Cedar Valley South Plant"
PERIOD = "September 2026"
_MONTHLY_SHELL = (Path(__file__).resolve().parents[1] /
                  "templates" / "monthly_report" / "shell.docx")


def _picture(label: str, color: str, *, landscape: bool = True) -> BytesIO:
    """Return a small, labelled invented PNG without any external assets."""
    size = (1200, 675) if landscape else (675, 1200)
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    width, height = image.size
    draw.rectangle((12, 12, width - 12, height - 12), outline=color, width=16)
    draw.rectangle((80, height // 2 - 80, width - 80, height // 2 + 80), fill=color)
    draw.text((56, 56), "SYNTHETIC QA ONLY", fill=color)
    draw.text((56, 118), label, fill=color)
    stream = BytesIO()
    image.save(stream, format="PNG")
    stream.seek(0)
    return stream


def _write_table(document: Document, values: tuple[tuple[str, ...], ...]) -> None:
    table = document.add_table(rows=len(values), cols=len(values[0]))
    table.style = "Table Grid"
    for row, cells in zip(table.rows, values):
        for cell, value in zip(row.cells, cells):
            cell.text = value


def _picture_paragraph(document: Document, caption: str, color: str) -> None:
    paragraph = document.add_paragraph()
    paragraph.add_run(caption + "\n")
    paragraph.add_run().add_picture(_picture(caption, color), width=Inches(6.2))


def build_reference_report(output: Path | str) -> Path:
    """Create one fresh source report, refusing to overwrite an existing file."""
    output = Path(output)
    if output.exists():
        raise FileExistsError("Choose a fresh destination; synthetic references are never overwritten")
    output.parent.mkdir(parents=True, exist_ok=True)

    # Start from the shipped monthly-report shell so its styles, margins and
    # Word structure exercise the same importer/design path as a report the
    # application creates.  The shell is content-free; every visible fixture
    # value below is invented.
    document = Document(_MONTHLY_SHELL)
    document.core_properties.title = f"{CONTRACT} Monthly Report"
    document.core_properties.subject = "Synthetic Starting Report fixture"
    document.add_heading(CONTRACT, 0)
    document.add_paragraph(f"Monthly Report · {PERIOD}")
    document.add_paragraph(f"Sites: {NORTH} and {SOUTH}")
    _picture_paragraph(document, "Cover photograph — Cedar Valley Administration Building", "navy")

    document.add_heading("1 Organizational Chart", 1)
    _picture_paragraph(document, "Organization chart", "teal")
    _picture_paragraph(document, "Business-hours outage procedure", "green")
    _picture_paragraph(document, "After-hours outage procedure", "maroon")
    _write_table(document, (
        ("Facility", "Role", "Name", "Phone", "Email"),
        (NORTH, "Site director", "Alex Rowan", "555-0101", "alex.rowan@example.test"),
        (SOUTH, "Plant lead", "Jordan Vale", "555-0102", "jordan.vale@example.test"),
    ))

    document.add_heading("2 Monthly Activity Summary", 1)
    document.add_paragraph("September 2026: Synthetic inspection follow-up is complete.")

    document.add_heading("3 Monthly Scorecards", 1)
    document.add_paragraph("Thermal capacity is a contract standing record; figures below are invented QA values.")
    _write_table(document, (
        ("Facility", "Service", "Required capacity", "Available capacity", "Units"),
        (NORTH, "Steam", "120", "150", "klb/hr"),
        (SOUTH, "Steam", "85", "110", "klb/hr"),
    ))
    _write_table(document, (
        ("Facility", "Service", "Required capacity", "Available capacity", "Units"),
        (NORTH, "Chilled water", "340", "420", "tons"),
        (SOUTH, "Chilled water", "225", "290", "tons"),
    ))

    document.add_heading("4 MBCx Reports", 1)
    document.add_paragraph("Synthetic commissioning status is retained for layout coverage.")

    document.add_heading("5 Maintenance Schedule / In-House Maintenance", 1)
    document.add_paragraph("Synthetic maintenance layout section.")

    document.add_heading("6 Sub-Contractor Status", 1)
    _write_table(document, (
        ("Facility", "Work area", "Preferred subcontractor", "Contact name", "E-mail", "Phone", "Active ENFRA MSA (checkbox)"),
        (NORTH, "Boiler service", "Northwind Mechanical", "Morgan Lee", "morgan.lee@example.test", "555-0103", "[x]"),
        (SOUTH, "Controls", "Southline Controls", "Casey Park", "casey.park@example.test", "555-0104", "[ ]"),
    ))

    # Section 7, Water Treatment Reports, is deliberately absent.  It proves
    # that a source report's per-report section selection is not turned into a
    # contract-wide default or silently reintroduced during Starting Report save.

    document.add_heading("8 Equipment Performance Issues", 1)
    document.add_paragraph("No synthetic performance issues are open.")

    document.add_heading("9 Priority Capital Renewal List", 1)
    _write_table(document, (
        ("Facility", "Priority", "Recommendation", "Asset", "Status", "Source note"),
        (NORTH, "High", "Renew synthetic steam valve", "CSV-101", "Planned", "Invented QA record"),
        (SOUTH, "Medium", "Plan synthetic chiller controls renewal", "CSC-202", "Tracked", "Invented QA record"),
    ))

    document.add_heading("10 Pending & Declined Proposals", 1)
    document.add_paragraph("No synthetic proposals are included.")
    document.add_heading("11 Training Summary", 1)
    document.add_paragraph("Synthetic training layout section.")
    document.save(output)
    return output


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: qa_reference_report_fixture.py OUTPUT.docx")
    print(build_reference_report(sys.argv[1]))
