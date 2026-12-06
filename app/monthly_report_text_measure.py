"""Measured text widths for native DOCX layout decisions.

Widths are measured with the same metric-compatible fonts the renderer
substitutes for Word families (see runtime/fonts.conf): fontconfig resolves a
family to its deployed substitute, and a resolution is trusted only when the
resolved family is the requested family or a known metric-compatible
substitute for it. Anything else returns None so callers keep their previous
conservative behavior instead of measuring with the wrong glyphs.
"""
from __future__ import annotations

import struct
import subprocess
from functools import lru_cache
from pathlib import Path

# Word family -> deployed families with identical advance metrics.
_SUBSTITUTES = {
    "arial": {"liberation sans", "tex gyre heros", "nimbus sans", "arimo"},
    "arial narrow": {"tex gyre heros cn", "liberation sans narrow",
                     "nimbus sans narrow"},
    "helvetica": {"liberation sans", "tex gyre heros", "nimbus sans", "arimo"},
    "helvetica neue": {"liberation sans", "tex gyre heros", "nimbus sans", "arimo"},
    "times new roman": {"liberation serif", "tex gyre termes", "nimbus roman", "tinos"},
    "times": {"liberation serif", "tex gyre termes", "nimbus roman", "tinos"},
    "calibri": {"carlito"},
    "cambria": {"caladea"},
    "courier new": {"liberation mono", "tex gyre cursor", "nimbus mono", "cousine"},
    "georgia": {"gelasio"},
}

# Filename fallback when fontconfig is unavailable: substitute family ->
# (regular, bold, italic, bold-italic) basenames searched under /usr/share/fonts.
_FALLBACK_FILES = {
    "liberation sans": ("LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf",
                        "LiberationSans-Italic.ttf", "LiberationSans-BoldItalic.ttf"),
    "liberation serif": ("LiberationSerif-Regular.ttf", "LiberationSerif-Bold.ttf",
                         "LiberationSerif-Italic.ttf", "LiberationSerif-BoldItalic.ttf"),
    "liberation mono": ("LiberationMono-Regular.ttf", "LiberationMono-Bold.ttf",
                        "LiberationMono-Italic.ttf", "LiberationMono-BoldItalic.ttf"),
    "carlito": ("Carlito-Regular.ttf", "Carlito-Bold.ttf",
                "Carlito-Italic.ttf", "Carlito-BoldItalic.ttf"),
    "caladea": ("Caladea-Regular.ttf", "Caladea-Bold.ttf",
                "Caladea-Italic.ttf", "Caladea-BoldItalic.ttf"),
    "tex gyre heros cn": ("texgyreheroscn-regular.otf", "texgyreheroscn-bold.otf",
                          "texgyreheroscn-italic.otf", "texgyreheroscn-bolditalic.otf"),
    "tex gyre heros": ("texgyreheros-regular.otf", "texgyreheros-bold.otf",
                       "texgyreheros-italic.otf", "texgyreheros-bolditalic.otf"),
    "tex gyre termes": ("texgyretermes-regular.otf", "texgyretermes-bold.otf",
                        "texgyretermes-italic.otf", "texgyretermes-bolditalic.otf"),
    "tex gyre cursor": ("texgyrecursor-regular.otf", "texgyrecursor-bold.otf",
                        "texgyrecursor-italic.otf", "texgyrecursor-bolditalic.otf"),
    "nimbus sans narrow": ("NimbusSansNarrow-Regular.otf", "NimbusSansNarrow-Bold.otf",
                           "NimbusSansNarrow-Oblique.otf", "NimbusSansNarrow-BoldOblique.otf"),
    "nimbus sans": ("NimbusSans-Regular.otf", "NimbusSans-Bold.otf",
                    "NimbusSans-Italic.otf", "NimbusSans-BoldItalic.otf"),
    "nimbus roman": ("NimbusRoman-Regular.otf", "NimbusRoman-Bold.otf",
                     "NimbusRoman-Italic.otf", "NimbusRoman-BoldItalic.otf"),
    "dejavu sans": ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf",
                    "DejaVuSans-Oblique.ttf", "DejaVuSans-BoldOblique.ttf"),
    "dejavu serif": ("DejaVuSerif.ttf", "DejaVuSerif-Bold.ttf",
                     "DejaVuSerif-Italic.ttf", "DejaVuSerif-BoldItalic.ttf"),
}

_FONT_DIRS = ("/usr/share/fonts", "/usr/share/texmf/fonts")
_MEASURE_SIZE = 2048


def _acceptable(requested: str, resolved: str) -> bool:
    requested, resolved = requested.casefold().strip(), resolved.casefold().strip()
    return resolved == requested or resolved in _SUBSTITUTES.get(requested, set())


def _fallback_file(family: str, bold: bool, italic: bool):
    names = []
    requested = family.casefold().strip()
    for candidate in (requested, *_SUBSTITUTES.get(requested, ())):
        files = _FALLBACK_FILES.get(candidate)
        if files:
            names.append(files[(2 if italic else 0) + (1 if bold else 0)])
    for name in names:
        for root in _FONT_DIRS:
            for path in Path(root).rglob(name):
                return path
    return None


@lru_cache(maxsize=128)
def resolve_font_file(family: str, bold: bool, italic: bool):
    """Deployed font file with the requested family's advance metrics, or None."""
    if not family or not family.strip():
        return None
    style = " ".join(part for part, wanted in (("Bold", bold), ("Italic", italic)) if wanted)
    pattern = family.strip() + (f":style={style}" if style else "")
    try:
        result = subprocess.run(
            ["fc-match", "--format=%{file}|%{family}|%{weight}", pattern],
            capture_output=True, timeout=5, check=True)
        file, resolved_family, weight = result.stdout.decode("utf-8", "replace").strip().split("|", 2)
        path = Path(file)
        # A bold request measured with a regular face underestimates width;
        # that direction is unsafe, so reject it. The reverse only overestimates.
        if bold and float(weight) < 180:
            return _fallback_file(family, bold, italic)
        if path.is_file() and _acceptable(family, resolved_family):
            return path
        return _fallback_file(family, bold, italic)
    except (OSError, subprocess.SubprocessError, ValueError):
        return _fallback_file(family, bold, italic)


@lru_cache(maxsize=64)
def _font(path: str):
    from PIL import ImageFont
    try:
        return ImageFont.truetype(path, _MEASURE_SIZE)
    except (OSError, ValueError):
        return None


def _sfnt_metrics(path: Path):
    """(ascent, line height) in em from hhea/OS-2 tables, or None.

    Renderers use the typo metrics when OS/2 fsSelection requests them and
    the hhea metrics otherwise; line height includes the line gap either way.
    """
    try:
        data = path.read_bytes()
        if data[:4] == b"ttcf":
            offset = struct.unpack_from(">I", data, 12)[0]
            data = data[offset:]
        if data[:4] not in (b"\x00\x01\x00\x00", b"OTTO", b"true", b"typ1"):
            return None
        tables = {}
        count = struct.unpack_from(">H", data, 4)[0]
        for index in range(count):
            tag, _checksum, table_offset, _length = struct.unpack_from(">4sIII", data, 12 + 16 * index)
            tables[tag.decode("latin1")] = table_offset
        units = struct.unpack_from(">H", data, tables["head"] + 18)[0]
        if not units:
            return None
        hhea = tables["hhea"]
        ascent, descent, gap = struct.unpack_from(">hhh", data, hhea + 4)
        os2 = tables.get("OS/2")
        if os2 is not None:
            selection = struct.unpack_from(">H", data, os2 + 62)[0]
            if selection & 0x80:  # USE_TYPO_METRICS
                ascent, descent, gap = struct.unpack_from(">hhh", data, os2 + 68)
        line = (ascent - descent + gap) / units
        if line <= 0 or ascent <= 0:
            return None
        return ascent / units, line
    except (OSError, KeyError, struct.error, IndexError):
        return None


@lru_cache(maxsize=64)
def _metrics_for(path: str):
    parsed = _sfnt_metrics(Path(path))
    if parsed is not None:
        return parsed
    font = _font(path)
    if font is None:
        return None
    ascent, descent = font.getmetrics()
    return ascent / _MEASURE_SIZE, (ascent + descent) / _MEASURE_SIZE


def font_metrics(family: str, bold: bool, italic: bool):
    """(ascent_em, line_height_em) for the family, or None if unmeasurable."""
    path = resolve_font_file(family, bold, italic)
    return None if path is None else _metrics_for(str(path))


def text_width_pt(text: str, family: str, size_pt: float, bold: bool, italic: bool,
                  *, spacing_pt: float = 0.0, scale_pct: float = 100.0):
    """Measured advance width in points, or None if the font is unmeasurable."""
    path = resolve_font_file(family, bold, italic)
    if path is None:
        return None
    font = _font(str(path))
    if font is None:
        return None
    try:
        width = font.getlength(text) * size_pt / _MEASURE_SIZE
    except (ValueError, OSError):
        return None
    return width * scale_pct / 100.0 + spacing_pt * len(text)


def wrapped_line_count(text: str, char_widths, first_width: float, rest_width: float) -> int:
    """Greedy word-wrap line count from per-character measured widths.

    ``char_widths[i]`` is the advance of ``text[i]``. Words longer than a line
    break by character, as Word and LibreOffice break them.
    """
    if not text:
        return 1
    lines = 1
    available = first_width
    used = 0.0
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char == "\n":
            lines += 1
            available = rest_width
            used = 0.0
            index += 1
            continue
        if char == " ":
            if used:
                used += char_widths[index]
            index += 1
            continue
        end = index
        while end < length and text[end] not in (" ", "\n"):
            end += 1
        word_width = sum(char_widths[index:end])
        if used and used + word_width > available:
            lines += 1
            available = rest_width
            used = 0.0
        if word_width <= available:
            used += word_width
        else:
            # Break the overlong word by character across lines.
            for position in range(index, end):
                if used and used + char_widths[position] > available:
                    lines += 1
                    available = rest_width
                    used = 0.0
                used += char_widths[position]
        index = end
    return lines
