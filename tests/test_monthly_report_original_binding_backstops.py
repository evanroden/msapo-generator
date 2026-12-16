"""#1418: every path that keeps an oversized original binds it to its project.

An original kept without a project binding can never be rehydrated by any
project. The print-normalization backstop binds at write time when the caller
knows the project; the section/cover replacement uploads link after the
ordinary shrink path keeps the original.
"""
from io import BytesIO

import pytest
from PIL import Image

from app import monthly_report_image_upload as images


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    return tmp_path


def _photo_bytes():
    stream = BytesIO()
    Image.linear_gradient("L").resize((2400, 1600)).convert("RGB").save(stream, "PNG", compress_level=0)
    return stream.getvalue()


def test_normalize_backstop_binds_kept_original_to_the_project(store, monkeypatch):
    from app import monthly_report_docx as docx
    monkeypatch.setattr(docx, "image_byte_limit", lambda **_: 60_000)
    raw = _photo_bytes()
    image = docx.normalize_report_image(raw, ".png", contract="USH", key="unity")
    assert len(image.data) <= 60_000
    import hashlib
    name = hashlib.sha256(raw).hexdigest() + ".orig"
    assert images.rehydrate_original(name, contract="USH", key="unity") == raw
    assert images.rehydrate_original(name, contract="OTHER", key="unity") is None
    assert images.rehydrate_original(name, contract="USH", key="other") is None


def test_normalize_backstop_without_project_keeps_original_unbound(store, monkeypatch):
    from app import monthly_report_docx as docx
    monkeypatch.setattr(docx, "image_byte_limit", lambda **_: 60_000)
    raw = _photo_bytes()
    docx.normalize_report_image(raw, ".png")
    import hashlib
    name = hashlib.sha256(raw).hexdigest() + ".orig"
    # Kept (the report still works) but deliberately unreadable: no project
    # ever proved it used these bytes.
    assert images.load_original(name) == raw
    assert images.rehydrate_original(name, contract="USH", key="unity") is None


def test_bind_photo_original_links_only_kept_originals_with_a_project(store):
    raw, shrunk = b"original" * 100, b"shrunk" * 10
    name = images.keep_original(raw, used=shrunk)
    bound = images.PhotoUploadOutcome(shrunk, name, len(raw), len(shrunk))
    images.bind_photo_original(bound, contract="USH", key="unity")
    assert images.rehydrate_original(name, contract="USH", key="unity") == raw
    assert images.rehydrate_original(name, contract="OTHER", key="unity") is None
    # Never compressed, or no known project: no binding is recorded.
    plain = images.PhotoUploadOutcome(shrunk, None, len(shrunk), len(shrunk))
    images.bind_photo_original(plain, contract="USH", key="unity")
    images.bind_photo_original(bound, contract=None, key=None)
    entry = [e for e in images._original_index_entries() if e.get("original") == name][0]
    assert len(entry["projects"]) == 1


def test_replacement_upload_paths_bind_photo_originals():
    from pathlib import Path
    import app.monthly_report_section_ui as section_ui
    import app.monthly_report_cover_ui as cover_ui
    section = Path(section_ui.__file__).read_text()
    cover = Path(cover_ui.__file__).read_text()
    assert "bind_photo_original(outcome, contract=profile.contract" in section
    assert "bind_photo_original(outcome, contract=profile.contract" in cover
    assert "def _replacement_pictures(section, p, plan, *, profile=None):" in section
    assert "def _upload_picture(block, title, prefix, assets, *, profile=None):" in cover


def test_editor_replacement_paths_pass_the_project_to_normalization():
    from pathlib import Path
    import app.monthly_report_editor as editor
    import app.monthly_report_guided as guided
    assert "contract=state.profile.contract, key=state.profile.key" in Path(editor.__file__).read_text()
    assert "contract=state.profile.contract, key=state.profile.key" in Path(guided.__file__).read_text()
