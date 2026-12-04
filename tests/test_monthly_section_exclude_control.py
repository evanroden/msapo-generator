"""In-place section exclusion during editing (Evan, 2026-12-04).

Each section carries its own Include checkbox where the operator scrolls
to it. Unchecking excludes the section through the existing omission
semantics (content kept, re-includable, persistent) and every following
section renumbers in the editor and in the generated report.
"""
from io import BytesIO

from docx import Document
from streamlit.testing.v1.element_tree import Block

from app import monthly_report_library as library
from app.monthly_report_docx import _build_docx
from app.monthly_report_model import ReportPeriod, included_sections
from app.monthly_report_section_help import editor_section_title
from test_cover_import_task_ui import current
from test_monthly_report_ui import monthly


def _path(root, target, path=()):
    if root is target:
        return path
    if isinstance(root, Block):
        for index, child in root.children.items():
            result = _path(child, target, (*path, index))
            if result is not None:
                return result
    return None


def _include_box(app, title):
    return next(w for w in app.checkbox
                if w.label == f"Include {title} in this report")


def _heading_texts(app):
    return [h.value for h in app.subheader]


def _section_heading(app, draft, key):
    """The rendered heading element for one section, numbered as shown."""
    section = next(s for s in draft.sections if s.key == key)
    title = editor_section_title(section) or section.title
    numbered = next((s for s in included_sections(draft.sections)
                     if s.key == key), None)
    text = f"{numbered.number}. {title}" if numbered else title
    return next(h for h in app.subheader if h.value == text)


def _assert_box_at_section(app, draft, key, following_key=None):
    section = next(s for s in draft.sections if s.key == key)
    box = _include_box(app, section.title)
    heading_path = _path(app._tree, _section_heading(app, draft, key))
    box_path = _path(app._tree, box)
    assert heading_path is not None and box_path is not None
    assert heading_path < box_path, (
        f"{section.title} include control is not at its section")
    if following_key is not None:
        following_path = _path(app._tree, _section_heading(app, draft, following_key))
        assert box_path < following_path, (
            f"{section.title} include control is not at its section")


def test_include_control_renders_at_each_section(monkeypatch, tmp_path):
    app = monthly(monkeypatch, tmp_path)
    assert not app.exception
    draft = current(app)
    keys = [s.key for s in draft.sections]
    for index, key in enumerate(keys):
        following = keys[index + 1] if index + 1 < len(keys) else None
        _assert_box_at_section(app, draft, key, following)


def test_excluding_subcontractors_at_the_section_renumbers_editor_and_output(monkeypatch, tmp_path):
    app = monthly(monkeypatch, tmp_path)
    assert not app.exception
    before = current(app)
    matrix_before = next(b for b in before.blocks if b.key == "subcontractor_matrix")
    _assert_box_at_section(app, before, "subcontractors", "water")

    _include_box(app, "Sub-Contractor Status").uncheck().run()
    assert not app.exception
    omitted = current(app)
    assert omitted.omitted_sections == ("subcontractors",)
    assert next(b for b in omitted.blocks
                if b.key == "subcontractor_matrix") == matrix_before

    headings = _heading_texts(app)
    assert "6. Sub-Contractor Status" not in headings
    assert "Sub-Contractor Status" in headings  # left out, unnumbered
    assert "6. Water Treatment Reports" in headings
    assert "7. Water Treatment Reports" not in headings
    assert "10. Training Summary" in headings
    assert "11. Training Summary" not in headings

    document = Document(BytesIO(_build_docx(omitted)))
    text = "\n".join(p.text for p in document.paragraphs)
    assert "6. Water Treatment Reports" in text
    assert "7. Water Treatment Reports" not in text
    assert "10. Training Summary" in text
    assert "Sub-Contractor Status" not in document._element.xml

    _include_box(app, "Sub-Contractor Status").check().run()
    assert not app.exception
    restored = current(app)
    assert restored.omitted_sections == ()
    assert next(b for b in restored.blocks
                if b.key == "subcontractor_matrix") == matrix_before
    headings = _heading_texts(app)
    assert "6. Sub-Contractor Status" in headings
    assert "7. Water Treatment Reports" in headings
    document = Document(BytesIO(_build_docx(restored)))
    text = "\n".join(p.text for p in document.paragraphs)
    assert "6. Sub-Contractor Status" in text
    assert "7. Water Treatment Reports" in text


def test_left_out_section_keeps_its_way_back_in_place(monkeypatch, tmp_path):
    app = monthly(monkeypatch, tmp_path)
    _include_box(app, "Sub-Contractor Status").uncheck().run()
    assert not app.exception
    omitted = current(app)
    assert omitted.omitted_sections == ("subcontractors",)
    # The way back sits where the section sat: its own unchecked control
    # between its heading and the next section, with restoring guidance.
    _assert_box_at_section(app, omitted, "subcontractors", "water")
    assert not _include_box(app, "Sub-Contractor Status").value
    assert any("Not included in this report" in c.value and "restore" in c.value
               for c in app.caption)
    # Its editor is gone while left out: between its heading and the next
    # section, the include checkbox is the only interactive control.
    start = _path(app._tree, _section_heading(app, omitted, "subcontractors"))
    end = _path(app._tree, _section_heading(app, omitted, "water"))
    interactive = {"data_editor", "text_area", "text_input", "selectbox",
                   "multiselect", "file_uploader", "button", "toggle",
                   "number_input", "date_input", "checkbox"}
    between = []

    def collect(root, trail=()):
        if isinstance(root, Block):
            for index, child in root.children.items():
                collect(child, (*trail, index))
        elif start < trail < end and getattr(root, "type", "") in interactive:
            between.append(root)

    collect(app._tree)
    assert [w.label for w in between] == ["Include Sub-Contractor Status in this report"]


def test_exclusion_persists_across_save_and_reload(monkeypatch, tmp_path):
    app = monthly(monkeypatch, tmp_path)
    before = current(app)
    _include_box(app, "Sub-Contractor Status").uncheck().run()
    assert not app.exception
    assert current(app).omitted_sections == ("subcontractors",)
    next(w for w in app.text_input if w.label == "Prepared by").set_value(
        "Synthetic Editor").run()
    next(w for w in app.button if w.label == "Save shared version").click().run()
    assert not app.exception
    saved = library.load_snapshot(
        before.profile.contract, before.profile.key, ReportPeriod(2026, 9))
    assert saved.draft.omitted_sections == ("subcontractors",)
    numbers = {s.key: s.number for s in included_sections(saved.draft.sections)}
    assert "subcontractors" not in numbers
    assert numbers["water"] == "6"
    assert numbers["training"] == "10"
