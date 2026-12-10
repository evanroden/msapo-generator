"""One picture chooser that explains a wrong file instead of refusing it silently.

The browser's own type filter only says a file "is not allowed". Here any file
can be chosen; a picture is returned as usual, and anything else gets one
plain sentence saying where it belongs. Nothing is read or changed for it.
"""
from pathlib import Path

PICTURE_SUFFIXES = (".png", ".jpg", ".jpeg", ".heic", ".heif", ".webp")
_DOCUMENT_SUFFIXES = (".pdf", ".docx", ".xlsx", ".csv", ".txt")


def picture_problem(name: str) -> str:
    """The sentence for a chosen file that is not a picture; empty for a picture."""
    suffix = Path(name or "").suffix.lower()
    if suffix in PICTURE_SUFFIXES:
        return ""
    if suffix in _DOCUMENT_SUFFIXES:
        return ("That file is a document, not a picture. Add it under Add source files "
                "and it will be read there. This picture box was left unchanged.")
    return ("That file is not a picture this report can use. Choose a PNG, JPG, HEIC or "
            "WebP image. The report was left unchanged.")


def picture_uploader(label, **options):
    """st.file_uploader for pictures: returns only pictures, explains the rest."""
    import streamlit as st
    options.pop("type", None)
    chosen = st.file_uploader(label, **options)
    if chosen is None:
        return chosen
    many = isinstance(chosen, list)
    files = chosen if many else [chosen]
    good = [f for f in files if not picture_problem(f.name)]
    problems = {picture_problem(f.name) for f in files if picture_problem(f.name)}
    for problem in sorted(problems):
        st.info(problem)
    if many:
        return good
    return good[0] if good else None
