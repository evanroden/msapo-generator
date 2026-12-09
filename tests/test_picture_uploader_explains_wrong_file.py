"""A wrong file in a picture box gets one plain sentence, never a silent refusal."""
from types import SimpleNamespace

import pytest

from app import monthly_report_picture_uploader as module


@pytest.mark.parametrize("name", ["a.png", "B.JPG", "c.jpeg", "d.heic", "e.heif", "f.webp"])
def test_pictures_pass(name):
    assert module.picture_problem(name) == ""


@pytest.mark.parametrize("name", ["a.pdf", "b.docx", "c.xlsx", "d.csv", "e.txt"])
def test_documents_point_to_source_files(name):
    assert "Add source files" in module.picture_problem(name)


def test_other_files_name_the_usable_types():
    assert "PNG, JPG, HEIC or WebP" in module.picture_problem("x.exe")
    assert "PNG, JPG, HEIC or WebP" in module.picture_problem("")


def _fake(monkeypatch, result):
    shown = []
    st = SimpleNamespace(file_uploader=lambda label, **kw: (shown.append(kw), result)[1],
                         info=lambda text: shown.append(text))
    monkeypatch.setitem(__import__("sys").modules, "streamlit", st)
    return shown


def test_single_wrong_file_returns_none_and_explains(monkeypatch):
    shown = _fake(monkeypatch, SimpleNamespace(name="report.pdf"))
    assert module.picture_uploader("Photo", type=["png"], key="k") is None
    assert "type" not in shown[0] and any("Add source files" in str(s) for s in shown[1:])


def test_many_files_keep_pictures_and_explain_the_rest(monkeypatch):
    good, bad = SimpleNamespace(name="a.png"), SimpleNamespace(name="b.pdf")
    shown = _fake(monkeypatch, [good, bad])
    assert module.picture_uploader("Photos", accept_multiple_files=True) == [good]
    assert len(shown) == 2


def test_nothing_chosen_shows_nothing(monkeypatch):
    shown = _fake(monkeypatch, None)
    assert module.picture_uploader("Photo") is None and len(shown) == 1
