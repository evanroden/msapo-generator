"""Deterministic DOCX assembly with recoverable PDF conversion.

The committed shell contains only styles and page chrome, never client assets.
Runtime library assets are resolved by hash. Missing content fails explicitly;
it must never vanish silently from a finished report.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from collections.abc import Callable
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import logging
import hashlib
import tempfile
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from PIL import Image, ImageChops, ImageDraw, ImageOps

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION_START
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from docx.text.paragraph import Paragraph

from app.image_open import open_image, image_formats_for_suffix
from app.monthly_report_render_compat import rendering_docx
from app import pdf_converter
from app import monthly_report_render_jobs as monthly_render_jobs
from app.ocr import SUPPORTED_IMAGE_SUFFIXES, _MAX_PIXELS_PER_FRAME
from app.monthly_report_image_upload import image_upload_limit
from app.monthly_report_cover_images import image_byte_limit, image_size_error, check_cover_headroom, cover_codec_header
from app.monthly_report_checks import preflight
from app.monthly_report_capital_replacement import source_read_session
from app.monthly_report_model import ReportDraft, display_sections, fold_continuation_tables, included_sections, report_filename, used_block_keys, used_asset_references
from app.monthly_report_picture_titles import CONTACTS_HEADING, PICTURE_LABELS, letters, title_pages


SHELL_PATH = Path(__file__).resolve().parents[1] / "templates" / "monthly_report" / "shell.docx"
FIXED_TIME = datetime(2000, 1, 1, tzinfo=timezone.utc)
OCEAN = "092B24"  # Matches --enfra-ocean in the existing application CSS.


@dataclass(frozen=True)
class ReportImage:
    data: bytes
    extension: str
    width: int
    height: int


def normalize_report_image(raw: bytes, suffix: str, *, line_art: bool = False,
                           frame: tuple[float, float] = (7, 9), dpi: int = 200,
                           preserve_transparency: bool = False, cover_photo: bool = False,
                           frame_index: int | None = None,
                           use_original: bool = False,
                           exact_gray: bool = False,
                           contract: str | None = None,
                           key: str | None = None) -> ReportImage:
    """Print normalization; vision still uses the stricter OCR request budgets.

    Line art must stay lossless, so the JPEG-only vision encoder is unsuitable
    here. Share its formats and pixel limit, and check size BEFORE decoding.
    Logos opt into their original alpha channel. Never infer transparency by
    removing white or dark pixels: those can be intentional parts of a mark.
    """
    # Ordinary photos are shrunk to print size below, so they may arrive larger
    # than the 30 MiB storage cap. Logos, line art and transparent marks stay strict.
    photo = not (line_art or preserve_transparency)
    if len(raw) > (image_upload_limit(cover_photo=cover_photo) if photo else image_byte_limit(cover_photo=cover_photo)):
        if photo and not cover_photo:
            raise ValueError(f"Choose an image no larger than {image_upload_limit() // (1024 * 1024)} MiB. "
                             "Export a smaller copy; your current artwork is unchanged.")
        raise ValueError(image_size_error(cover_photo=cover_photo))
    if photo and not cover_photo and len(raw) > image_byte_limit():
        # Oversized originals are re-encoded below; keep the uploaded bytes.
        # When the using project is known, bind the kept original to it at
        # write time so only that project can read it back (#1418).
        from app.monthly_report_image_upload import keep_original
        if keep_original(raw, contract=contract, key=key) is None:
            raise ValueError(image_size_error(cover_photo=cover_photo))
    if suffix.lower() not in SUPPORTED_IMAGE_SUFFIXES:
        raise ValueError("Choose a supported image format, such as PNG or JPEG.")
    if dpi not in (96, 150, 200) or min(frame) <= 0 or max(frame) > 11:
        raise ValueError("Invalid report image frame.")
    if frame_index is not None:
        if suffix.lower() != ".mpo" or cover_photo:
            raise ValueError("Frame selection is available only for MPO source pages.")
        from app.mpo_images import frame_count as mpo_frame_count
        count = mpo_frame_count(raw)
        if type(frame_index) is not int or not 0 <= frame_index < count:
            raise ValueError("Selected MPO frame does not exist.")
    if cover_photo:
        check_cover_headroom(len(raw))
        header = cover_codec_header(raw)
        if header is not None:
            if header.width * header.height > _MAX_PIXELS_PER_FRAME:
                raise ValueError("Image is too large to decode safely. Resize it before uploading.")
            check_cover_headroom(len(raw), pixels=header.width * header.height,
                                 image_format=header.format, coefficient_bytes=header.coefficient_bytes)
    if suffix.lower() in {".heic", ".heif", ".hif"}:
        from pillow_heif import register_heif_opener
        register_heif_opener(thumbnails=False)
    try:
        opened = open_image(BytesIO(raw), formats=image_formats_for_suffix(suffix, cover_photo=cover_photo))
    except Image.DecompressionBombError as exc:
        raise ValueError("Image is too large to decode safely. Resize it before uploading.") from exc
    with opened as image:
        if frame_index is not None:
            image.seek(frame_index)
        if image.width * image.height > _MAX_PIXELS_PER_FRAME:
            raise ValueError("Image is too large to decode safely. Resize it before uploading.")
        try:
            frame_count = getattr(image, "n_frames", 1)
        except TypeError as exc:
            raise ValueError("Image frame information could not be read. Export a fresh single-image copy.") from exc
        if frame_count != 1 and frame_index is None:
            raise ValueError("Choose a single image; use a PDF for multiple pages.")
        if cover_photo:
            if image.format not in ("PNG", "JPEG", "WEBP", "HEIF"):
                raise ValueError("Choose a PNG, JPEG, WebP or HEIC/HEIF photograph.")
            if header is not None and (image.format, image.width, image.height) != (header.format, header.width, header.height):
                raise ValueError("Choose a fresh PNG or JPEG export; the photograph's dimensions are inconsistent.")
            check_cover_headroom(len(raw), pixels=image.width * image.height, image_format=image.format,
                                 coefficient_bytes=header.coefficient_bytes if header else 0)
        target = (round(frame[0] * dpi), round(frame[1] * dpi))
        # All print paths must reduce BEFORE EXIF's transpose/copy. Cover
        # photos already did this; previously non-cover photos and PNG artwork
        # could allocate another 15M-pixel raster at the source dimensions.
        # Account for rotation so geometry stays identical after transposing.
        orientation = image.getexif().get(274, 1)
        source_target = target[::-1] if orientation in (5, 6, 7, 8) else target
        # Pillow's thumbnail applies JPEG draft decoding where available.
        # An operator-chosen original (#1243) keeps its full dimensions;
        # only the format normalization below still applies.
        if not use_original:
            image.thumbnail(source_target, Image.Resampling.LANCZOS)
        oriented = ImageOps.exif_transpose(image)
        if not preserve_transparency and oriented.mode == "RGB":
            # RGB photographs need neither a full RGBA copy nor an all-opaque
            # alpha mask. Print quality/pixels remain unchanged.
            normalized = oriented
        else:
            rgba = oriented.convert("RGBA")
            if preserve_transparency:
                # Stored normalization keeps the historical saved-asset digest.
                # Only the disposable export derivative clears hidden RGB.
                normalized = rgba
            else:
                normalized = Image.new("RGB", rgba.size, "white")
                normalized.paste(rgba, mask=rgba.getchannel("A"))
        lossless = line_art or preserve_transparency
        if exact_gray and lossless and normalized.mode == "RGB":
            # A page whose three channels are identical loses nothing as a
            # single-channel PNG, and it takes about a third of the bytes.
            red, green, blue = normalized.split()
            if (ImageChops.difference(red, green).getbbox() is None
                    and ImageChops.difference(green, blue).getbbox() is None):
                normalized = red
        output = BytesIO()
        normalized.save(output, format="PNG" if lossless else "JPEG",
                        **({"optimize": True} if lossless else
                           {"quality": 92 if use_original else 82, "optimize": True}))
        return ReportImage(output.getvalue(), "png" if lossless else "jpg", *normalized.size)


@dataclass(frozen=True)
class ReportPackage:
    docx: bytes
    pdf: bytes | None
    docx_name: str
    pdf_name: str
    fingerprint: str
    pdf_error: str = ""
    source_view_digest: str = ""
    source_view_docx_sha256: str = ""
    source_view_art_digest: str = ""
    contents_notice: str = ""
    generated_contents: bool = False
    design: object = None  # designs.UsedDesign


def canonical_docx(raw: bytes) -> bytes:
    """python-docx fixes XML timestamps, but zipfile otherwise adds wall time."""
    output = BytesIO()
    with ZipFile(BytesIO(raw)) as source, ZipFile(output, "w", ZIP_DEFLATED) as target:
        for name in sorted(source.namelist()):
            info = ZipInfo(name, (2000, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o600 << 16
            target.writestr(info, source.read(name))
    return output.getvalue()


def _save(document) -> bytes:
    core = document.core_properties
    core.author = "Email Process Control"
    core.last_modified_by = "Email Process Control"
    core.created = FIXED_TIME
    core.modified = FIXED_TIME
    core.revision = 1
    core.title = "Operations and Maintenance Monthly Review"
    core.subject = ""
    core.comments = ""
    # python-docx ships a stock preview thumbnail. Do not accidentally ship it
    # as a supposed branding asset in the content-free shell or generated file.
    rels = document.part.package.rels
    for key, rel in list(rels.items()):
        if rel.reltype.endswith("/thumbnail"):
            del rels[key]
    for zoom in document.settings.element.iter(qn("w:zoom")):
        zoom.set(qn("w:percent"), zoom.get(qn("w:percent")) or "100")  # Word requires it beside "best fit".
    from app.monthly_report_word_order import settle
    settle(document)
    buffer = BytesIO()
    document.save(buffer)
    return canonical_docx(buffer.getvalue())


def _field(paragraph, instruction: str) -> None:
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), instruction)
    paragraph._p.append(field)


def _configure_section(section, *, content: bool, address: str = "") -> None:
    section.orientation = WD_ORIENT.PORTRAIT
    section.page_width, section.page_height = Inches(8.5), Inches(11)
    section.top_margin = section.bottom_margin = Inches(0.75 if content else 0)
    section.left_margin = section.right_margin = Inches(0.75 if content else 0)
    section.header_distance = section.footer_distance = Inches(0.3)
    # Headers/footers link to the previous section by default. Explicitly
    # unlink all three variants so a divider can never inherit contact chrome.
    section.different_first_page_header_footer = False
    for part in (section.header, section.footer, section.first_page_header,
                 section.first_page_footer, section.even_page_header, section.even_page_footer):
        part.is_linked_to_previous = False
        for child in list(part._element):
            part._element.remove(child)
        part.add_paragraph()
    if content:
        section.header.paragraphs[0].text = "ENFRA | Operations and Maintenance"
        footer = section.footer.paragraphs[0]
        if address:
            footer.add_run(address + "  |  ")
        footer.add_run("Page ")
        _field(footer, "PAGE")


def create_shell(path: Path) -> None:
    """Reproducible build helper; runtime generation only reads the checked shell."""
    document = Document()
    normal = document.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(11)
    normal.paragraph_format.space_after = Pt(8)
    for style_name, size in (("Title", 30), ("Heading 1", 23), ("Heading 2", 16)):
        style = document.styles[style_name]
        style.font.name = "Calibri"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string(OCEAN)
    _configure_section(document.sections[0], content=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_save(document))


def _divider_asset(section, blocks):
    """An explicit current divider is a design choice; an empty one is not."""
    divider = blocks.get('divider_' + section.key)
    if divider is not None:
        return divider.asset_hashes[0] if divider.source != 'Omit' and divider.asset_hashes else ''
    return section.divider_asset


def outline(draft: ReportDraft) -> tuple[tuple[str, tuple[str, ...], int], ...]:
    """Include dedicated image pages; text/table overflow remains an estimate."""
    from app.monthly_report_designs import _digest
    try:
        native_design = bool(_digest(draft.profile))
    except (OSError, ValueError):
        # An unresolvable design still gets the previous conservative estimate;
        # the actual generator reports the design problem separately.
        native_design = True
    all_blocks = {b.key: b for b in draft.blocks}
    blocks = {key: block for key, block in all_blocks.items() if block.source != "Omit"}
    result = []
    def image_count(spec, block):
        from app.monthly_report_visuals import org_groups, photo_count
        try:
            from app.monthly_report_asset_layout import picture_runs
            return len(org_groups(block.org_nodes)) if block.org_nodes else len(tuple(picture_runs(block, draft.sources))) if spec.type == "image_grid" else len(block.asset_hashes)
        except ValueError:
            return 0  # Preflight explains the invalid chart/layout; no preview crash.
    section_plan = display_sections(draft) if native_design else _builtin_semantic_sections(draft)
    for section in section_plan:
        images = sum(image_count(b, blocks[b.key]) for b in section.blocks if b.key in blocks)
        has_other = any(blocks[b.key].text or blocks[b.key].rows or blocks[b.key].extra_tables for b in section.blocks if b.key in blocks)
        divider = int(native_design or bool(_divider_asset(section, all_blocks)))
        result.append((f"{section.number}. {section.title}",
                       tuple(b.key for b in section.blocks if b.key in blocks), divider + max(1, images + int(has_other))))
    return tuple(result)


def _display_page(document, *, label: str, title: str, subtitle: str = "", light: bool = False) -> None:
    paragraph = document.add_paragraph()
    paragraph.paragraph_format.space_before = Inches(2.2)
    paragraph.paragraph_format.left_indent = Inches(0.75)
    run = paragraph.add_run(label)
    run.bold = True
    run.font.size = Pt(22)
    run.font.color.rgb = RGBColor.from_string("FFFFFF" if light else OCEAN)
    paragraph = document.add_paragraph(title, "Title")
    paragraph.paragraph_format.left_indent = Inches(0.75)
    paragraph.paragraph_format.right_indent = Inches(0.75)
    if light:
        for run in paragraph.runs:
            run.font.color.rgb = RGBColor(255, 255, 255)
    if subtitle:
        paragraph = document.add_paragraph(subtitle)
        paragraph.paragraph_format.left_indent = Inches(0.75)
        paragraph.paragraph_format.right_indent = Inches(0.75)


def _body_items(document):
    body = document.element.body
    return [node for node in body if node.tag != qn("w:sectPr")]


def _plain_line(text: str) -> str:
    text = text.strip()
    for prefix in ("- ", "• ", "## "):
        if text.startswith(prefix):
            text = text[len(prefix):]
    return " ".join(text.split())


_PPR_AFTER_KEEP_NEXT = tuple("w:" + name for name in (
    "keepLines", "pageBreakBefore", "framePr", "widowControl", "numPr", "suppressLineNumbers",
    "pBdr", "shd", "tabs", "suppressAutoHyphens", "kinsoku", "wordWrap", "overflowPunct", "topLinePunct",
    "autoSpaceDE", "autoSpaceDN", "bidi", "adjustRightInd", "snapToGrid", "spacing", "ind",
    "contextualSpacing", "mirrorIndents", "suppressOverlap", "jc", "textDirection", "textAlignment",
    "textboxTightWrap", "outlineLvl", "divId", "cnfStyle", "rPr", "sectPr", "pPrChange"))


def _follow_anchors(text_items, placed_tables) -> None:
    """Move each anchored table under the paragraph it followed in the source.

    Matching is by the paragraph's own words, in order, so edited or removed
    wording simply leaves that table where it is (after the text).
    """
    texts = [_plain_line("".join(node.xpath(".//w:t/text()"))) if node.tag == qn("w:p") else None
             for node in text_items]
    cursor, last = 0, {}
    for (anchor, nodes), _ in placed_tables:
        anchor = _plain_line(anchor)
        if not anchor or not nodes:
            continue
        index = next((i for i in range(cursor, len(texts)) if texts[i] == anchor), None)
        if index is None:
            continue
        target = last.get(index, text_items[index])
        if index not in last:
            # The paragraph now introduces its table: keep the two together
            # so a table's heading never ends a page on its own (#1780).
            properties = text_items[index].get_or_add_pPr()
            if properties.find(qn("w:keepNext")) is None:
                properties.insert_element_before(OxmlElement("w:keepNext"), *_PPR_AFTER_KEEP_NEXT)
        for node in nodes:
            target.addnext(node)
            target = node
        last[index] = target
        cursor = index


def _after_pictures(text_items, picture_items, placed_tables) -> None:
    """Text that followed a section's pictures in the source follows them again.

    Only an anchored table that recorded such a paragraph moves anything:
    from that paragraph through the table, placed after the last picture.
    """
    if not picture_items:
        return
    texts = [_plain_line("".join(node.xpath(".//w:t/text()"))) if node.tag == qn("w:p") else None
             for node in text_items]
    # Last group first: each moves to just after the pictures, so groups
    # with different titles keep their source order (#1780).
    for (anchor, nodes), table in reversed(placed_tables):
        lead = _plain_line(getattr(table, "lead", ""))
        if not lead or not nodes or lead not in texts:
            continue
        start = text_items[texts.index(lead)]
        if start.getparent() is None or nodes[-1].getparent() is None:
            continue
        body = list(start.getparent())
        # Tables sharing one lead (a list split across Word tables) move
        # together, so no fragment is left before the pictures (#1780).
        ends = [other[-1] for (_, other), shared in placed_tables
                if other and _plain_line(getattr(shared, "lead", "")) == lead
                and other[-1].getparent() is start.getparent()]
        first, last = body.index(start), max(body.index(node) for node in (nodes[-1], *ends))
        if body.index(picture_items[0]) < first or last < first:
            continue  # already after the pictures, or not where it was placed
        target = picture_items[-1]
        for node in body[first:last + 1]:
            target.addnext(node)
            target = node


def _text(document, text: str) -> None:
    for line in text.splitlines():
        if not line.strip():
            continue
        if line.startswith(("- ", "• ")):
            document.add_paragraph(line[2:], "List Bullet")
        elif line.startswith("## "):
            document.add_paragraph(line[3:], "Heading 2")
        else:
            document.add_paragraph(line)


def estimate_bytes(draft: ReportDraft, asset_loader: Callable[[str], bytes] | None = None) -> int:
    included_keys = used_block_keys(draft)
    used_blocks = [b for b in draft.blocks if b.key in included_keys and b.source != "Omit"]
    references = used_asset_references(draft)
    from app.monthly_report_visuals import org_groups, photo_count
    # Generated page images, including editable charts/grids, occupy space too.
    generated = 0
    for block in used_blocks:
        if block.org_nodes:
            try:
                generated += 200_000 * len(org_groups(block.org_nodes))
            except ValueError:
                pass  # The content check explains an invalid chart.
        elif block.asset_hashes and any(s.key == block.key and s.type == "image_grid" for section in draft.sections for s in section.blocks):
            from app.monthly_report_asset_layout import picture_runs
            generated += 150_000 * len(tuple(picture_runs(block, draft.sources)))
    generated += 250_000 * sum(bool(s.divider_asset) for s in included_sections(draft.sections))
    return 150_000 + generated + sum(len(b.text.encode()) + sum(len(c.encode()) for row in b.rows for c in row)
                        + sum(len(c.encode()) for t in b.extra_tables for row in (t.columns, *t.rows) for c in row)
                        for b in used_blocks) + (
        sum(len(asset_loader(ref)) for ref in references) if asset_loader else 0
    )


def estimated_output_ranges(estimated_bytes: int) -> tuple[tuple[int, int], tuple[int, int]]:
    """Broad Word/PDF allowances around tracked bytes, not a trial render.

    The existing estimate counts source artwork and approximated page images,
    but packaged Word graphics and PDF compression can differ substantially.
    These ranges are deliberately provisional; finished sizes remain exact.
    """
    tracked = max(1, estimated_bytes)
    return ((max(1, tracked // 10), tracked * 7),
            (max(1, tracked // 20), tracked * 6))


def _picture(document, raw: bytes, *, width: float = 7, height: float = 8,
             inset: float = 0, page_break_before: bool = False,
             keep_with_next: bool = False, alt_text: str = "",
             center_frame_height: float | None = None) -> None:
    paragraph = document.add_paragraph()
    paragraph.paragraph_format.left_indent = Inches(inset)
    paragraph.paragraph_format.space_after = Pt(0)
    if page_break_before:
        paragraph.paragraph_format.page_break_before = True
    if keep_with_next:
        # A source-page image must stay on the same physical page as the
        # caption paragraph that follows it; otherwise the renderer can
        # leave an orphan caption alone on the next page.
        paragraph.paragraph_format.keep_with_next = True
    if center_frame_height is not None:
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        with open_image(BytesIO(raw), formats=("JPEG", "PNG")) as image:
            scale = min(width / image.width, height / image.height)
            picture_height = image.height * scale
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        paragraph.paragraph_format.right_indent = Inches(inset)
        paragraph.paragraph_format.first_line_indent = Inches(0)
        paragraph.paragraph_format.space_before = Inches(max(0, (center_frame_height - picture_height) / 2))
    _fit_picture(paragraph.add_run(), raw, width, height, alt_text=alt_text)


def _stacked_pair(first: bytes, second: bytes) -> bool:
    """Two wide pictures exported at the same size fit one page together."""
    sizes = []
    for raw in (first, second):
        with open_image(BytesIO(raw), formats=("JPEG", "PNG")) as image:
            sizes.append(image.size)
    (width, height), other = sizes
    return sizes[0] == other and height > 0 and width / height >= 1.6


def _fit_picture(run, raw, width, height, *, alt_text=""):
    with open_image(BytesIO(raw), formats=("JPEG", "PNG")) as image:
        if image.width * image.height > _MAX_PIXELS_PER_FRAME:
            raise ValueError("Resolved image exceeds the pixel limit.")
        scale = min(width / image.width, height / image.height)
        shape = run.add_picture(BytesIO(raw), width=Inches(image.width * scale), height=Inches(image.height * scale))
        if alt_text:
            shape._inline.docPr.set("descr", alt_text)
            shape._inline.docPr.set("title", alt_text)


def _divider_background(document, raw):
    """Full-page photo behind editable Word text; crop only divider artwork."""
    normalized = normalize_report_image(raw, ".png", frame=(8.5, 11), dpi=150)
    with open_image(BytesIO(normalized.data), formats=("JPEG",)) as image:
        # Monochrome only the photo; the bands drawn below stay colored.
        # The original user-supplied artwork is never modified.
        page = ImageOps.fit(ImageOps.grayscale(image).convert("RGB"), (1275, 1650), Image.Resampling.LANCZOS)
    # A solid band guarantees title contrast regardless of the supplied photo.
    draw = ImageDraw.Draw(page)
    draw.rectangle((0, 290, 1275, 1050), fill="#" + OCEAN)
    draw.rectangle((0, 290, 1275, 305), fill="#d9ee6c")
    buffer = BytesIO()
    page.save(buffer, "JPEG", quality=85, optimize=True)
    paragraph = document.add_paragraph()
    paragraph.paragraph_format.space_after = Pt(0)
    paragraph.paragraph_format.line_spacing = Pt(1)
    inline = paragraph.add_run().add_picture(BytesIO(buffer.getvalue()), width=Inches(8.5), height=Inches(11))._inline
    anchor = OxmlElement("wp:anchor")
    for key, value in {"distT":"0", "distB":"0", "distL":"0", "distR":"0", "simplePos":"0", "relativeHeight":"0", "behindDoc":"1", "locked":"0", "layoutInCell":"1", "allowOverlap":"1"}.items():
        anchor.set(key, value)
    simple = OxmlElement("wp:simplePos")
    simple.set("x", "0"); simple.set("y", "0")
    anchor.append(simple)
    for axis in ("H", "V"):
        position = OxmlElement("wp:position" + axis)
        position.set("relativeFrom", "page")
        offset = OxmlElement("wp:posOffset"); offset.text = "0"
        position.append(offset); anchor.append(position)
    anchor.append(inline.extent)
    anchor.append(OxmlElement("wp:wrapNone"))
    for child in list(inline):
        anchor.append(child)
    inline.getparent().replace(inline, anchor)


def _distribute_width(total, weights, *, minimum):
    """Share ``total`` by weight, keeping every column at least ``minimum``."""
    count = len(weights)
    if count == 0 or total <= 0:
        return []
    weight_total = sum(weights)
    if count * minimum >= total:
        widths = [max(1, total * weight // weight_total) for weight in weights]
    else:
        widths = [max(minimum, total * weight // weight_total) for weight in weights]
        if sum(widths) > total:
            widths = [max(1, width * total // sum(widths)) for width in widths]
    widths[widths.index(max(widths))] += total - sum(widths)
    return widths


def _fit_imported_table_columns(table, columns, rows):
    """Size thermal-capacity columns to their longest unbroken token.

    Equal fixed widths split long values mid-word in the PDF, so a restored
    value can be present in the Word file yet unsearchable in the actual PDF.
    Widths stay within the table's existing total so the page layout is kept.

    A hyphenated token needs more than its own length: it usually shares its
    line with other words, and the PDF renderer may break after a hyphen when
    the line runs out mid-token (e.g. "AHU-TEST-04" printed as "AHU-" /
    "TEST-04", unsearchable). So a column holding a hyphenated token is sized
    for that token plus the longest other word that can share its line.
    Space-separated words break cleanly between words and stay searchable
    after whitespace normalisation, so they need no extra room.
    """
    grid = table._tbl.find(qn("w:tblGrid"))
    if grid is None or not columns:
        return
    total = sum(int(column.get(qn("w:w")) or 0) for column in grid)
    if total <= 0:
        return
    weights = []
    for index in range(len(columns)):
        longest = 1
        for values in (columns, *rows):
            if index >= len(values) or values[index] is None:
                continue
            words = str(values[index]).split()
            if not words:
                continue
            candidate = max(map(len, words))
            for position, word in enumerate(words):
                if "-" in word and len(words) > 1:
                    line_mate = max(len(other) for offset, other in enumerate(words) if offset != position)
                    candidate = max(candidate, len(word) + 1 + line_mate)
            longest = max(longest, candidate)
        weights.append(longest)
    widths = _distribute_width(total, weights, minimum=900)
    table.autofit = False
    for column, width in zip(table.columns, widths):
        column.width = Inches(width / 1440)


def _table_font_size(table, has_header, header_rows=1):
    """ENFRA's reports set wide schedules (asset lists, capacity tables) in 7 pt.

    A wide grid of short labels, such as the monthly work-order grid, keeps
    the ordinary size; long headings or a long list need the compact size.
    """
    rows, columns = table.rows, len(table.columns)
    headings = ([" ".join(cell.text.split()) for row in rows[:header_rows] for cell in row.cells]
                if rows and has_header else [])
    schedule = len(rows) > 20 or any(len(title) > 12 for title in headings)
    if columns >= 7 and schedule:
        return 7
    if columns == 6 and schedule:
        return 8
    return 9 if columns > 6 else 10


def _title_band(columns):
    """Only the importer's own placeholders ("Column 2" ...) mark a title band."""
    return (len(columns) >= 2 and bool(str(columns[0]).strip())
            and all(title == f"Column {n}" for n, title in enumerate(columns[1:], 2)))


def _band_label(text):
    """A campus or group label in capitals, or a one-line message."""
    text = " ".join(text.split())
    return bool(text) and (text.isupper() or len(text.split()) >= 4)


def _format_table(table, has_header, header_rows=1, partial_rows=()):
    """Keep site labels with their row and repeat column titles on overflow.

    A data row whose text is only in its first cell is a group band (a campus
    name, "NEW EQUIPMENT") or a one-line message; it spans the whole table as
    in the source reports instead of squeezing into the first column.
    """
    width = len(table.columns)
    size = Pt(_table_font_size(table, has_header, header_rows))
    for index, row in enumerate(table.rows):
        properties = row._tr.get_or_add_trPr()
        properties.append(OxmlElement("w:cantSplit"))
        heading = index < header_rows and has_header
        if heading:
            properties.append(OxmlElement("w:tblHeader"))
        cells = row.cells
        band = (not heading and width >= 3 and index not in partial_rows
                and _band_label(cells[0].text)
                and not any(cell.text.strip() for cell in cells[1:]))
        if band:
            merged = cells[0].merge(cells[-1])
            # Word keeps each merged cell's empty paragraph; drop them so the
            # band is one line high.
            for paragraph in merged.paragraphs[1:]:
                if not paragraph.text.strip():
                    paragraph._p.getparent().remove(paragraph._p)
            cells = [merged]
        seen = set()
        cells = [cell for cell in cells if not (id(cell._tc) in seen or seen.add(id(cell._tc)))]
        for cell in cells:
            if heading:
                shading = OxmlElement("w:shd")
                shading.set(qn("w:val"), "clear")
                shading.set(qn("w:color"), "auto")
                shading.set(qn("w:fill"), OCEAN)
                cell._tc.get_or_add_tcPr().append(shading)
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.space_after = Pt(4 if size.pt >= 10 else 1)
                paragraph.paragraph_format.keep_with_next = heading or bool(band)
                for run in paragraph.runs:
                    run.font.size = size
                    if heading:
                        run.font.color.rgb = RGBColor(255, 255, 255)
                        run.bold = True
                    elif band:
                        run.bold = True


def _keep_capital_tail(document, table, header_rows):
    """Balance a compact generic Capital table without changing its source."""
    section = document.sections[-1]
    if any(value is None for value in (section.page_height, section.top_margin, section.bottom_margin)):
        return
    usable_height = (section.page_height - section.top_margin - section.bottom_margin) // 635
    from app.monthly_report_table_pagination import keep_compact_final_rows_together
    keep_compact_final_rows_together(table, header_rows=header_rows, usable_height_twips=usable_height)


@source_read_session()
def assemble_docx(draft: ReportDraft, *, acknowledged_fingerprint: str = "",
                  asset_loader: Callable[[str], bytes] | None = None, source_view=None) -> bytes:
    from app.monthly_report_section_control import verify_custom_page_scope
    verify_custom_page_scope(draft)
    checks = preflight(draft, estimate_bytes(draft, asset_loader))
    blocking = [c.message for c in checks if c.blocking]
    if blocking:
        raise ValueError(" ".join(blocking))
    if any(not c.blocking for c in checks) and acknowledged_fingerprint != draft.fingerprint:
        raise ValueError("Acknowledge the warnings for this version of the report.")
    from app.monthly_report_inspection_review import verify_output_sources
    from app.monthly_report_capital_replacement import verify_originals as verify_capital_sources
    from app.monthly_report_source_scope import verify_incident_originals
    verify_output_sources(draft)
    verify_capital_sources(draft)
    verify_incident_originals(draft)
    output = _build_docx(draft, asset_loader=asset_loader, source_view=source_view)
    verify_output_sources(draft)
    verify_capital_sources(draft)
    verify_incident_originals(draft)
    return output


def _build_docx(draft, *, asset_loader=None, source_view=None):
    """Internal layout assembler. Final output always uses assemble_docx's gate."""
    from app.monthly_report_source_view_runtime import render_operation
    from app.monthly_report_text_cleanup import clean_draft
    from app.monthly_report_asset_site_scope import scope_asset_tables_to_report
    draft, _ = clean_draft(draft)
    draft = scope_asset_tables_to_report(draft)
    with render_operation(draft, source_view) as operation:
        return _build_verified_docx(draft, asset_loader=asset_loader, source_view=operation.view)


def _proposal_has_printable_content(draft, section):
    """Whether current proposal content exists beyond the printed "None"."""
    from app.monthly_report_text_cleanup import _block as clean_block
    blocks = {block.key: block for block in draft.blocks}

    def cells_have_text(rows):
        return any(cell is not None and str(cell).strip() for row in rows for cell in row)

    for spec in section.blocks:
        block = blocks.get(spec.key)
        if block is None or block.source == "Omit":
            continue
        # Assembly applies the same cleanup before rendering. Use its result
        # here too, including when the editor asks about a not-yet-cleaned draft.
        block = clean_block(block)
        if (block.text.strip() or block.org_nodes or block.asset_hashes
                or cells_have_text(block.rows)
                or any(cells_have_text(table.rows) for table in block.extra_tables)):
            return True
    return any(item.included and not item.carryover_candidate
               and item.category == "proposal" for item in draft.follow_ups)


def _builtin_semantic_sections(draft):
    # An included Proposals section always prints: current proposals, or
    # "None" when there are none (owner decision 2026-12-29).
    sections = display_sections(draft)
    # Built-in organization combines charts, contacts and outage procedures.
    # Its contents, divider and page title must describe the actual blocks,
    # rather than presenting outage diagrams as an organizational chart.
    from app.monthly_report_organization_titles import organization_title
    if title := organization_title(draft):
        sections = tuple(replace(section, title=title)
                         if section.key == "organization" and section.title == "Organizational Chart"
                         else section for section in sections)
    return sections


def _build_verified_docx(draft, *, asset_loader=None, source_view=None):
    from app.monthly_report_designs import source_for, is_master
    from app.monthly_report_master_successor import project_for_render
    draft = project_for_render(draft)
    source = source_for(draft.profile)
    if source is not None:
        from app.monthly_report_native_layout import build_native_docx
        return build_native_docx(draft, source, asset_loader=asset_loader, master=is_master(draft.profile), source_view=source_view)
    if source_view is not None:
        raise ValueError("A compatibility source view requires its pinned original native design.")
    # Automatic source-page labels stay off client pages (#1780). Carried
    # replacement years print as they are, with no review tag (owner, 31 Dec
    # 2026: no warning about unchecked years anywhere).
    from app.monthly_report_client_captions import hide_source_page_labels
    draft = hide_source_page_labels(draft)
    document = Document(SHELL_PATH)
    # Override the shell's stock blue theme without modifying the content-free
    # shell or importing any private branding into git.
    for node in document.styles.element.iter():
        if node.get(qn("w:themeColor")) == "accent1":
            node.attrib.pop(qn("w:themeColor"), None)
            node.attrib.pop(qn("w:themeShade"), None)
            node.attrib.pop(qn("w:themeTint"), None)
            node.set(qn("w:val") if node.tag == qn("w:color") else qn("w:color"), OCEAN)
        if node.get(qn("w:themeFill")) == "accent1":
            for name in ("themeFill", "themeFillTint", "themeFillShade"):
                node.attrib.pop(qn("w:" + name), None)
            node.set(qn("w:fill"), "EDF3F0")
    for border in document.styles["Title"].element.xpath("./w:pPr/w:pBdr"):
        border.getparent().remove(border)
    blocks = {b.key: b for b in draft.blocks}
    def cover_asset(key):
        block = blocks.get(key)
        if block and block.source != "Omit" and block.asset_hashes:
            if asset_loader is None:
                raise ValueError("Cover image requires the library resolver.")
            return asset_loader(block.asset_hashes[0])
        return None

    logo = cover_asset("brand_logo")
    def configure_content(section):
        _configure_section(section, content=True, address=draft.address_line)
        if logo:
            paragraph = section.header.paragraphs[0]
            paragraph.clear()
            _fit_picture(paragraph.add_run(), logo, 2.5, 0.3)
    _configure_section(document.sections[0], content=False)
    _display_page(document, label=draft.profile.contract, title=draft.profile.title,
                  subtitle="Operations and Maintenance Monthly Review\n" + draft.period.label)
    client_logo = cover_asset("client_logo")
    if client_logo:
        _picture(document, client_logo, width=2.5, height=0.75, inset=0.75)
    for text in ("Prepared by: " + draft.prepared_by,
                 "Facilities: " + "; ".join(f.title for f in draft.profile.facilities),
                 "SYNTHETIC DEMONSTRATION — NOT A CLIENT REPORT" if draft.synthetic else ""):
        if text:
            paragraph = document.add_paragraph(text)
            paragraph.paragraph_format.left_indent = Inches(0.75)
            paragraph.paragraph_format.right_indent = Inches(0.75)
    photo = cover_asset("cover_photo")
    if photo:
        _picture(document, photo, width=7, height=3, inset=0.75)
    configure_content(document.add_section(WD_SECTION_START.NEW_PAGE))
    document.add_heading("Table of contents", 0)
    sections = _builtin_semantic_sections(draft)
    from app.monthly_report_contents_pagination import add_entry, mark_target
    for section in sections:
        add_entry(document, section)
    document.add_paragraph("Confidential — intended for the report recipients. Do not distribute without permission.")
    document.add_paragraph("Create. Sustain. Empower.")
    contact_tables = []
    for section in sections:
        divider_asset = _divider_asset(section, blocks)
        if divider_asset:
            _configure_section(document.add_section(WD_SECTION_START.NEW_PAGE), content=False)
            if asset_loader is None:
                raise ValueError("The divider image could not be resolved.")
            _divider_background(document, asset_loader(divider_asset))
            _display_page(document, label=f"Section {section.number}" if not section.appendix else f"Appendix {section.number}", title=section.title, light=True)
        configure_content(document.add_section(WD_SECTION_START.NEW_PAGE))
        heading = document.add_heading(f"{section.number}. {section.title}", 1)
        # An explicit body-page heading starts at the printable top in both
        # the full report and a standalone section preview. Inherited before
        # spacing is treated differently at a document start by renderers.
        heading.paragraph_format.space_before = Pt(0)
        mark_target(heading, section.key, sections.index(section))
        heading_end = len(_body_items(document))
        diagram_emitted = False
        for spec in section.blocks:
            block = blocks.get(spec.key)
            if block is None or block.source == "Omit":
                continue
            has_content = bool(block.text.strip() or block.rows or block.asset_hashes or block.org_nodes
                or any(table.columns and any(cell is not None and str(cell).strip()
                           for row in table.rows for cell in row) for table in block.extra_tables))
            workflow_landscape = (section.key == "organization"
                and spec.key in ("business_hours_workflow", "after_hours_workflow")
                and bool(block.asset_hashes))
            started_section = False
            text, own_title = block.text, []
            if workflow_landscape:
                # The first content can share its section heading. Later
                # workflows each begin a new physical landscape page.
                if len(_body_items(document)) > heading_end:
                    configure_content(document.add_section(WD_SECTION_START.NEW_PAGE))
                    started_section = True
                landscape = document.sections[-1]
                landscape.orientation = WD_ORIENT.LANDSCAPE
                landscape.page_width, landscape.page_height = Inches(11), Inches(8.5)
                body_width = (landscape.page_width - landscape.left_margin - landscape.right_margin) / Inches(1)
                body_height = (landscape.page_height - landscape.top_margin - landscape.bottom_margin) / Inches(1)
                # Leave a small inline-image inset and space for the section
                # break, heading or a short caption in the printable body.
                workflow_width, workflow_height = body_width - .25, body_height - .7
            elif has_content and document.sections[-1].orientation == WD_ORIENT.LANDSCAPE:
                configure_content(document.add_section(WD_SECTION_START.NEW_PAGE))
                started_section = True
            if (section.key == "organization" and spec.key == "contact_matrix"
                    and diagram_emitted and (block.text.strip() or block.rows or
                                          any(t.rows for t in block.extra_tables) or block.asset_hashes)):
                # A full-size chart and facility contacts have distinct jobs.
                # Never squeeze contact rows underneath the chart or split an
                # existing line into a new page without a human-readable title.
                # This is the generic fallback only: native design geometry
                # must be evaluated separately, never rewritten by this path.
                # The report's own title for its contact table takes the place
                # of the standard one.
                title, _, notes = block.text.strip().partition("\n")
                titled = not block.asset_hashes and title_pages(title) == ("contact_matrix",)
                heading = document.add_heading(title.strip() if titled else CONTACTS_HEADING, 2)
                heading.paragraph_format.page_break_before = not started_section
                if titled:
                    text, own_title = notes, [heading._p]
            # Each outage diagram has its own page after any earlier diagram.
            # Place authored text on the new page, or attach the break to
            # the first diagram when the block has no authored text.
            workflow_starts_page = (section.key == "organization" and diagram_emitted
                                    and spec.key in ("business_hours_workflow", "after_hours_workflow")
                                    and bool(block.text.strip() or block.asset_hashes)
                                    and not workflow_landscape)
            text_start = len(_body_items(document))
            _text(document, text)
            text_items = _body_items(document)[text_start:]
            if workflow_starts_page and text_items:
                Paragraph(text_items[0], document._body).paragraph_format.page_break_before = True
            placed_tables = []
            from app.monthly_report_visuals import org_groups, org_page, photo_count, photo_page
            if block.org_nodes:
                from app.monthly_report_workflow_uploads import WORKFLOW_KEYS
                if block.key in WORKFLOW_KEYS:
                    raise ValueError('Outage workflows must be uploaded screenshots or PDFs from the asset manager.')
                for index in range(len(org_groups(block.org_nodes))):
                    if index:
                        document.add_page_break()
                    _picture(document, org_page(block.org_nodes, index), height=7.7,
                             alt_text=PICTURE_LABELS["org_chart"])
            elif spec.type == "image_grid" and block.asset_hashes:
                if asset_loader is None:
                    raise ValueError("Photo pages require the library resolver.")
                from app.monthly_report_asset_layout import picture_runs, photo_run, document_caption_problems, style_document_caption
                if document_caption_problems(block, draft.sources):
                    raise ValueError('Shorten the source-page caption to at most three lines before generating.')
                for index, (is_document, indexes) in enumerate(picture_runs(block, draft.sources)):
                    if index:
                        document.add_page_break()
                    if is_document:
                        item = indexes[0]
                        _picture(document, asset_loader(block.asset_hashes[item]), height=7.7,
                                 keep_with_next=item < len(block.asset_captions) and bool(block.asset_captions[item]))
                        if item < len(block.asset_captions) and block.asset_captions[item]:
                            style_document_caption(document.add_paragraph(block.asset_captions[item], style="Caption"))
                    else:
                        _picture(document, photo_page(photo_run(block, indexes), asset_loader, 0), height=7.7)
            pictures = block.asset_hashes if not block.org_nodes and spec.type != "image_grid" else ()
            diagram_alt = PICTURE_LABELS.get(spec.key, "")
            # The contact page is already headed with this title.
            captions = tuple("" if spec.key == "contact_matrix" and letters(caption) == letters(CONTACTS_HEADING) else caption
                             for caption in block.asset_captions) + ("",) * len(pictures)
            index = page = 0
            while index < len(pictures):
                if asset_loader is None:
                    raise ValueError("Image and PDF-page assets require the library resolver.")
                raw = asset_loader(pictures[index])
                partner = (asset_loader(pictures[index + 1]) if index + 1 < len(pictures)
                           and not captions[index] and not captions[index + 1] else None)
                # The page break belongs to the next image paragraph. A
                # standalone break paragraph can consume an unwanted page
                # when a large preceding source page nearly fills the sheet.
                if (spec.key not in ("business_hours_workflow", "after_hours_workflow")
                        and partner is not None and _stacked_pair(raw, partner)):
                    # Other matching slides may share a page, as in the source.
                    _picture(document, raw, height=3.95,
                             page_break_before=page > 0 or (workflow_starts_page and not text_items),
                             alt_text=diagram_alt)
                    _picture(document, partner, height=3.95, alt_text=diagram_alt)
                    index += 2
                else:
                    plain_workflow = (workflow_landscape and not captions[index]
                                      and not block.text.strip() and not block.rows)
                    center_height = None
                    if workflow_landscape:
                        center_height = (body_height if started_section or page else workflow_height) if plain_workflow else 0
                    elif (spec.key in ("org_chart", "contact_matrix") and not captions[index]
                          and not block.text.strip() and not block.rows):
                        center_height = 8.5 if page == 0 else 9.5
                    _picture(document, raw,
                             width=workflow_width if workflow_landscape else 7,
                             height=workflow_height if workflow_landscape else 8,
                             page_break_before=page > 0 or (workflow_starts_page and not text_items),
                             keep_with_next=bool(captions[index]), alt_text=diagram_alt,
                             center_frame_height=center_height)
                    if captions[index]:
                        document.add_paragraph(captions[index], style="Caption")
                    index += 1
                page += 1
            picture_items = _body_items(document)[text_start + len(text_items):]
            if block.rows:
                width = len(spec.columns) or max(map(len, block.rows))
                table = document.add_table(rows=1 if spec.columns else 0, cols=width)
                table.style = "Light Shading Accent 1"
                if spec.columns:
                    for cell, col in zip(table.rows[0].cells, spec.columns):
                        cell.text = col.title
                for values in block.rows:
                    if len(values) > width:
                        raise ValueError(f"Too many table columns in {spec.key}.")
                    for cell, value in zip(table.add_row().cells, values):
                        cell.text = "" if value is None else str(value)
                _format_table(table, bool(spec.columns))
                if spec.key in ("capital_renewal", "end_of_life") and spec.columns:
                    _keep_capital_tail(document, table, 1)
                if spec.key == "contact_matrix":
                    contact_tables.append((heading, table))
            for imported in fold_continuation_tables(block.extra_tables):
                if not imported.columns or not any(c is not None and str(c).strip() for row in imported.rows for c in row):
                    continue
                table_start = len(_body_items(document))
                from app.monthly_report_training import matrix_title
                title = matrix_title(imported.reference)
                if title:
                    document.add_paragraph(title).paragraph_format.keep_with_next = True
                columns, rows = imported.columns, imported.rows
                # A source title band ("October 2026 Service Calls") above the
                # real column titles is stored as the first column name with
                # placeholder names beside it. Show it as the source did: a
                # full-width title over the actual headings.
                titled = _title_band(columns) and bool(rows)
                table = document.add_table(rows=1, cols=len(columns))
                table.style = "Light Shading Accent 1"
                if titled:
                    table.rows[0].cells[0].merge(table.rows[0].cells[-1]).text = columns[0]
                    columns, rows = tuple("" if v is None else str(v) for v in rows[0]), rows[1:]
                    if len(columns) > len(table.columns):
                        raise ValueError("An imported table has more cells than columns.")
                    for cell, title in zip(table.add_row().cells, columns):
                        cell.text = title
                else:
                    for cell, title in zip(table.rows[0].cells, columns):
                        cell.text = title
                partial = set()
                for values in rows:
                    if len(values) > len(table.columns):
                        raise ValueError("An imported table has more cells than columns.")
                    if len(values) < len(table.columns):
                        # A short source row is a data row with blanks, never a band.
                        partial.add(len(table.rows))
                    for cell, value in zip(table.add_row().cells, values):
                        cell.text = "" if value is None else str(value)
                # Limit bespoke widths to capacity; resizing onsite row cards
                # changes line breaks in otherwise unchanged PDF row values.
                if spec.key == "thermal_capacity":
                    _fit_imported_table_columns(table, imported.columns, imported.rows)
                _format_table(table, True, header_rows=2 if titled else 1, partial_rows=partial)
                if spec.key in ("capital_renewal", "end_of_life"):
                    _keep_capital_tail(document, table, 2 if titled else 1)
                if spec.key == "work_orders" and not titled:
                    # The generic 13-column table otherwise gives the site
                    # label the same narrow width as a month, splitting names
                    # and headings into single-letter fragments. Apply the
                    # existing guarded rolling-grid geometry to the copy.
                    from app.monthly_report_rolling_grid_style import fit_narrow_rolling_grid
                    fit_narrow_rolling_grid(table._tbl, imported.columns)
                if spec.key == "subcontractor_matrix":
                    from app.monthly_report_roster_pagination import keep_contact_groups
                    keep_contact_groups(table, imported.columns)
                emphasized = {index for index, expected in getattr(imported, 'bold_rows', ())
                              if 0 <= index < len(imported.rows)
                              and tuple(imported.rows[index]) == tuple(expected)}
                if emphasized:
                    # Report-site rows must read as emphasis, not decoration:
                    # bold plus a clear tint, other rows plainly unshaded.
                    from app.monthly_report_native_layout import EMPHASIS_FILL, _set_cell_shading
                    for index in range(len(imported.rows)):
                        for cell in table.rows[index + 1].cells:
                            _set_cell_shading(cell._tc, EMPHASIS_FILL if index in emphasized else None)
                            for paragraph in cell.paragraphs:
                                for run in paragraph.runs:
                                    run.bold = index in emphasized
                if spec.key == "contact_matrix":
                    contact_tables.append((heading, table))
                placed_tables.append(((getattr(imported, "anchor", ""), _body_items(document)[table_start:]), imported))
            _follow_anchors([*own_title, *text_items], placed_tables)
            _after_pictures(text_items, picture_items, placed_tables)
            if spec.key in ("org_chart", "business_hours_workflow", "after_hours_workflow") and (
                    block.org_nodes or block.asset_hashes):
                diagram_emitted = True
        carried = [item for item in draft.follow_ups if item.included
                   and not item.carryover_candidate
                   and ("issues" if item.category == "issue" else "proposals") == section.key]
        if carried:
            from app.monthly_report_followups import report_text
            if section.key != "issues":
                document.add_heading("Carried-forward items", 2)
            for item in carried:
                _text(document, report_text(item, draft.profile))
        elif section.key == "proposals" and not _proposal_has_printable_content(draft, section):
            _text(document, "None")
        if section.key == "issues":
            from app.monthly_report_issue_evidence_render import append_issue_evidence
            append_issue_evidence(document, draft)
    from app.monthly_report_generic_contact_balance import center_contact_table
    for heading, table in contact_tables:
        center_contact_table(document, heading, table)
    from app.monthly_report_table_separation import separate_adjacent_tables
    separate_adjacent_tables(document.element.body)
    return _save(document)


@source_read_session()
def generate_report(draft: ReportDraft, *, acknowledged_fingerprint: str = "",
                    asset_loader: Callable[[str], bytes] | None = None, source_view=None,
                    reuse_owner: str | None = None, reuse_asset_versions=()) -> ReportPackage:
    from contextlib import nullcontext
    from app import monthly_report_final_conversion_cache as final_cache
    report = (draft.profile.contract, draft.profile.key, draft.period.key)
    # Existing callers can opt into an explicitly established owner context
    # without adding kwargs to legacy Streamlit test doubles.
    owner_context = (final_cache.owner_scope(reuse_owner, report, reuse_asset_versions)
                     if reuse_owner is not None else nullcontext())
    try:
        with owner_context:
            with monthly_render_jobs.work_slot():
                return _generate_report(draft, acknowledged_fingerprint=acknowledged_fingerprint, asset_loader=asset_loader, source_view=source_view)
    except monthly_render_jobs.RenderBusy as exc:
        raise ValueError(str(exc)) from exc


def _generate_report(draft, *, acknowledged_fingerprint='', asset_loader=None, source_view=None):
    from app.monthly_report_source_view_runtime import render_operation
    from app.monthly_report_text_cleanup import clean_draft
    from app.monthly_report_asset_site_scope import asset_scope_issues, scope_asset_tables_to_report
    original_fingerprint = draft.fingerprint
    draft, _ = clean_draft(draft)
    if problems := asset_scope_issues(draft):
        raise ValueError(" ".join(problems))
    draft = scope_asset_tables_to_report(draft)
    if acknowledged_fingerprint:
        # The warnings shown for the original draft already use this same
        # cleaned, scoped view. Bind the acknowledgement to that view only
        # when it names the exact original revision; a stale acknowledgement
        # cannot become valid merely because a changed foreign row was hidden.
        acknowledged_fingerprint = (draft.fingerprint
                                    if acknowledged_fingerprint == original_fingerprint else '')
    with render_operation(draft, source_view) as operation:
        return _generate_verified_report(draft, acknowledged_fingerprint=acknowledged_fingerprint,
                                          asset_loader=asset_loader, operation=operation)


def _generate_verified_report(draft, *, acknowledged_fingerprint, asset_loader, operation):
    source_view = operation.view
    generated_contents = operation.original is None
    docx = assemble_docx(draft, acknowledged_fingerprint=acknowledged_fingerprint, asset_loader=asset_loader, source_view=source_view)
    # Retained native PNGs may still contain erased artwork under alpha zero.
    # This bounded derivative pass is separate from pixel-preserving metadata
    # stripping; neither operation changes the saved source/design/assets.
    from app.monthly_report_media_privacy import sanitize_package_media, sanitize_package_transparency
    docx = sanitize_package_transparency(docx)
    docx = sanitize_package_media(docx)
    from app import monthly_report_final_conversion_cache as final_cache
    # The operation was rederived from current source/receipt evidence, and
    # assemble_docx re-ran preflight and warning acknowledgement above. Reuse
    # only the actual PDF conversion, never that authority or Word assembly.
    with final_cache.verified_revision((
            draft.fingerprint, acknowledged_fingerprint,
            getattr(operation, "manifest_digest", ""), getattr(operation, "receipt_digest", ""),
            operation.art_digest, getattr(source_view, "receipt_sha256", ""))):
        pdf, error = _convert_report_pdf(draft, docx)
    from app.monthly_report_contents_review import contents_notice_for
    from app.monthly_report_contents_pagination import ensure_pdf_page_links, synchronize
    notice = contents_notice_for(draft.profile, finished=docx, sections=draft.sections, draft=draft)
    if generated_contents:
        selected = _builtin_semantic_sections(draft)
        pdf = ensure_pdf_page_links(pdf, selected)
        updated, generated_notice = synchronize(docx, pdf, selected)
        if generated_notice is not None:
            docx, notice = canonical_docx(updated), generated_notice
    from app.monthly_report_inspection_review import verify_output_sources
    from app.monthly_report_source_scope import verify_incident_originals
    verify_output_sources(draft)
    from app.monthly_report_capital_replacement import verify_originals as verify_capital_sources
    verify_capital_sources(draft)
    verify_incident_originals(draft)
    from app.monthly_report_designs import used_design
    return ReportPackage(docx, pdf, report_filename(draft, "docx"), report_filename(draft, "pdf"), draft.fingerprint, error,
                         source_view.receipt_sha256 if source_view is not None else "",
                         hashlib.sha256(docx).hexdigest() if source_view is not None else "",
                         operation.art_digest, notice, generated_contents,
                         used_design(draft.profile, view=source_view, artwork=operation.art_digest))


@source_read_session()
def retry_report_pdf(draft: ReportDraft, package: ReportPackage, *, source_view=None) -> ReportPackage:
    """Retry conversion without assembly/save; verify generated page caches."""
    if package.fingerprint != draft.fingerprint:
        raise ValueError("This Word file belongs to an earlier draft. Create files for the current report first.")
    from app.monthly_report_inspection_review import verify_output_sources
    from app.monthly_report_source_scope import verify_incident_originals
    verify_output_sources(draft)
    from app.monthly_report_capital_replacement import verify_originals as verify_capital_sources
    verify_capital_sources(draft)
    verify_incident_originals(draft)
    from app.monthly_report_source_view_runtime import cache_identity, render_operation
    # Preserve the legacy cached no-work path only when no scoped evidence
    # exists. Recorded/malformed evidence and even partial package tags must
    # still pass the independently verified operation below.
    if (package.pdf and source_view is None and not package.source_view_digest
            and not package.source_view_docx_sha256 and not package.source_view_art_digest
            and not cache_identity(draft)):
        return package
    try:
        with monthly_render_jobs.work_slot():
            with render_operation(draft, source_view) as operation:
                result = _retry_verified_report_pdf(draft, package, operation)
                verify_output_sources(draft)
                verify_capital_sources(draft)
                verify_incident_originals(draft)
                return result
    except monthly_render_jobs.RenderBusy as exc:
        raise ValueError(str(exc)) from exc


def _retry_verified_report_pdf(draft, package, operation):
    source_view = operation.view
    if package.fingerprint != draft.fingerprint:
        raise ValueError("This Word file belongs to an earlier draft. Create files for the current report first.")
    if package.source_view_digest or package.source_view_docx_sha256 or package.source_view_art_digest or source_view is not None:
        from app.monthly_report_compatibility_view import CompatibilityView
        if (not package.source_view_digest or not isinstance(source_view, CompatibilityView)
                or package.source_view_digest != source_view.receipt_sha256
                or package.source_view_docx_sha256 != hashlib.sha256(package.docx).hexdigest()
                or package.source_view_art_digest != operation.art_digest):
            raise ValueError("PDF retry requires the exact expected native source view and unchanged Word bytes.")
        from app.monthly_report_designs import source_for, is_master
        source = source_for(draft.profile)
        if source is None or is_master(draft.profile):
            raise ValueError("PDF retry requires the source view's pinned original design.")
    if package.pdf:
        return package
    pdf, error = _convert_report_pdf(draft, package.docx)
    from app.monthly_report_contents_pagination import ensure_pdf_page_links, synchronize
    if package.generated_contents:
        selected = _builtin_semantic_sections(draft)
        pdf = ensure_pdf_page_links(pdf, selected)
        docx, notice = synchronize(package.docx, pdf, selected)
        if notice is not None:
            return replace(package, docx=canonical_docx(docx), pdf=pdf, pdf_error=error, contents_notice=notice)
    return replace(package, pdf=pdf, pdf_error=error)


def _convert_report_pdf(draft, docx):
    pdf = None
    error = ""
    # The converter writes into the shared OUTPUT_DIR. A random stem prevents
    # collisions; both the actual and expected output paths are always cleaned.
    stem = "monthly-" + uuid4().hex
    expected_pdf = pdf_converter.OUTPUT_DIR / (stem + ".pdf")
    actual_pdf = None
    try:
        with tempfile.TemporaryDirectory(prefix="monthly-report-") as directory:
            input_path = Path(directory) / (stem + ".docx")
            from app.monthly_report_designs import render_profile_for
            # Keep the downloadable native Word file untouched. For the
            # disposable PDF-conversion copy only, bound verified photographic
            # JPEGs inherited from the pinned design. New uploaded photos,
            # diagrams, charts and non-JPEG art are not altered.
            from app.monthly_report_designs import source_for
            from app.monthly_report_pdf_image_budget import (
                compact_native_photos_for_pdf, release_transient_word_memory)
            from app.monthly_report_master_successor import project_for_render
            render_draft = project_for_render(draft)
            converted_copy = rendering_docx(docx, profile=render_profile_for(render_draft.profile))
            pinned_source = source_for(render_draft.profile)
            if pinned_source is not None:
                converted_copy = compact_native_photos_for_pdf(
                    converted_copy, pinned_source=pinned_source)
            # A retry can hold Word bytes created before this privacy boundary
            # existed. Clean only its disposable PDF input, not that download.
            from app.monthly_report_media_privacy import sanitize_package_transparency
            converted_copy = sanitize_package_transparency(converted_copy)
            from app import monthly_report_final_conversion_cache as final_cache
            # Hash the *actual disposable input*, not merely the draft or
            # downloadable DOCX: pinned photo budgets, renderer adaptations
            # and transparency scrubbing may all change conversion geometry.
            conversion = (hashlib.sha256(converted_copy).hexdigest(),
                          pdf_converter.PDF_BACKEND, pdf_converter.GOTENBERG_URL,
                          "lossless-final-v1")
            cached = final_cache.read(conversion)
            if cached is not None:
                return cached, ""
            input_path.write_bytes(converted_copy)
            del converted_copy
            release_transient_word_memory()
            actual_pdf = monthly_render_jobs.convert_to_pdf(input_path, wait_seconds=130, lossless_images=True)
            pdf = actual_pdf.read_bytes()
            if not pdf.startswith(b"%PDF-"):
                raise ValueError("The converter returned an invalid PDF.")
            final_cache.remember(conversion, pdf)
    except Exception as exc:  # noqa: BLE001 - keep the finished DOCX on any backend failure
        pdf = None
        if isinstance(exc, pdf_converter.PDFConversionTimeout):
            error = "PDF conversion took too long. The DOCX is ready to download."
        else:
            error = f"PDF conversion failed ({type(exc).__name__}). The DOCX is ready to download; retry PDF generation."
    finally:
        for path in {actual_pdf, expected_pdf} - {None}:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                # A cleanup failure must not discard either finished download.
                logging.getLogger(__name__).warning("Monthly-report temporary PDF cleanup failed")
    return pdf, error
