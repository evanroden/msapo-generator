"""Balance only proved, isolated current organization content in output copies.

Complex tables, mixed diagrams, authored captions, and uncertain page boundaries
retain their source layout. These changes never edit the saved design or assets.
"""
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Twips
from docx.table import Table
from docx.text.paragraph import Paragraph
from math import ceil


_DIAGRAM_HEADINGS = {
    'organizational chart', 'organization chart', 'organization and reporting lines',
    'contact matrix', 'facility contact matrix', 'facility contacts', 'organization contacts',
    'business hours workflow', 'business-hours workflow', 'after hours workflow',
    'after-hours workflow', 'workflow diagram', 'outage workflow',
}
_NONEMPTY = {qn('w:' + name) for name in (
    'drawing', 'pict', 'object', 'tab', 'sym', 'fldChar', 'instrText',
    'footnoteReference', 'endnoteReference', 'commentReference',
)}


def _active_page_break(node):
    if node.tag != qn('w:p'):
        return False
    flag = node.find('./' + qn('w:pPr') + '/' + qn('w:pageBreakBefore'))
    return flag is not None and flag.get(qn('w:val'), '1').casefold() not in {'0', 'off', 'false'}


def _effective_page_break_before(document, root):
    """Respect a chart's own break, including one inherited from its style."""
    paragraph = Paragraph(root, document._body)
    value = paragraph.paragraph_format.page_break_before
    style, seen = paragraph.style, set()
    while value is None and style is not None and style.style_id not in seen:
        seen.add(style.style_id)
        value = style.paragraph_format.page_break_before
        style = style.base_style
    if value is None:
        flag = document.styles.element.find(
            './' + qn('w:docDefaults') + '/' + qn('w:pPrDefault') + '/'
            + qn('w:pPr') + '/' + qn('w:pageBreakBefore'))
        value = flag is not None and flag.get(qn('w:val'), '1').casefold() not in {'0', 'off', 'false'}
    return bool(value)


def _empty_paragraph(node):
    return (node.tag == qn('w:p')
            and not any(item.tag in _NONEMPTY for item in node.iter())
            and not any(item.get(qn('w:type')) != 'page' for item in node.iter(qn('w:br')))
            and not any((item.text or '').strip() for item in node.iter(qn('w:t'))))


def _page_end_after(root):
    node = root.getnext()
    # A trailing blank paragraph still occupies a line and may carry arbitrary
    # spacing. Only a terminal section or a next paragraph that starts its own
    # page proves that no unmeasured content remains on this page.
    return node is None or node.tag == qn('w:sectPr') or _active_page_break(node)


def _chart_start(root):
    """Prove a page start and identify a preceding paragraph to budget."""
    anchor, title = root, False
    previous = root.getprevious()
    if (previous is not None and _empty_paragraph(previous) and _active_page_break(previous)
            and previous.find('.//' + qn('w:sectPr')) is None):
        # Native assembly can insert a blank paragraph whose own page-break
        # starts the picture page. It still occupies a line: the caller must
        # budget its effective style and spacing before placing the image.
        return True
    if previous is not None and previous.tag == qn('w:p'):
        text = ''.join(item.text or '' for item in previous.iter(qn('w:t'))).strip().casefold()
        if text in _DIAGRAM_HEADINGS and not any(item.tag in _NONEMPTY for item in previous.iter()):
            anchor, title = previous, True
    if _active_page_break(anchor):
        return title
    node = anchor.getprevious()
    if node is None:
        return title
    # The previous section's type does not prove how this section begins.
    # Blank paragraphs also occupy unknown space, so require an explicit page
    # break on the chart/heading or the beginning of the document.
    return None


def _geometry(plan, root):
    index = plan.owner.get(root)
    if index is None or not 0 <= index < len(plan.regions):
        return None
    return _emitted_geometry(root)


def _emitted_section_properties(root):
    # Section properties in Word apply to the content preceding them. Finish
    # can reserve additional header space on the emitted copy, so the source
    # plan's region properties are no longer reliable at this stage.
    properties = None
    node = root.getnext()
    while node is not None:
        if node.tag == qn('w:sectPr'):
            properties = node
        elif node.tag == qn('w:p'):
            properties = node.find('./' + qn('w:pPr') + '/' + qn('w:sectPr'))
        if properties is not None:
            break
        node = node.getnext()
    return properties


def _emitted_geometry(root):
    properties = _emitted_section_properties(root)
    if properties is None:
        return None
    alignment = properties.find(qn('w:vAlign'))
    if alignment is not None and alignment.get(qn('w:val'), 'top') != 'top':
        return None
    size, margin = properties.find(qn('w:pgSz')), properties.find(qn('w:pgMar'))
    if size is None or margin is None:
        return None
    columns = properties.find(qn('w:cols'))
    if columns is not None and (columns.get(qn('w:num'), '1') != '1'
                                or len(columns.findall(qn('w:col'))) > 1):
        return None
    try:
        width, height = int(size.get(qn('w:w'))), int(size.get(qn('w:h')))
        left, right, top, bottom = (int(margin.get(qn('w:' + side))) for side in ('left', 'right', 'top', 'bottom'))
        gutter = int(margin.get(qn('w:gutter'), '0'))
    except (ValueError, TypeError):
        return None
    # Gutter placement depends on mirrored/RTL section settings. Without a
    # proved side, preserve the source rather than cross a binding margin.
    if gutter != 0:
        return None
    if min(width, height) <= 0 or min(left, right, top, bottom) < 0:
        return None
    if width <= left + right or height <= top + bottom:
        return None
    return width, height, left, right, top, bottom


def _paragraph_budget(document, node, available_width, *, max_font=360, max_lines=1):
    """Budget simple lines and surrounding space; reject unknown layout."""
    paragraph = Paragraph(node, document._body)
    if any(item.tag in {qn('w:hyperlink'), qn('w:sdt'), qn('w:fldSimple'), qn('w:br')}
           for item in node.iter()):
        return None
    styles, seen = [], set()
    style = paragraph.style
    while style is not None and style.style_id not in seen:
        styles.append(style)
        seen.add(style.style_id)
        style = style.base_style
    formats = [paragraph.paragraph_format, *(style.paragraph_format for style in styles)]
    fonts = [style.font.size.twips for style in styles if style.font.size is not None]
    character_styles = []
    for run in paragraph.runs:
        if run.font.size is not None:
            fonts.append(run.font.size.twips)
        character_style, visited = run.style, set()
        while character_style is not None and character_style.style_id not in visited:
            visited.add(character_style.style_id)
            character_styles.append(character_style)
            if character_style.font.size is not None:
                fonts.append(character_style.font.size.twips)
            character_style = character_style.base_style
    defaults = document.styles.element.find('./' + qn('w:docDefaults'))
    if defaults is not None:
        default_size = defaults.find('./' + qn('w:rPrDefault') + '/' + qn('w:rPr') + '/' + qn('w:sz'))
        if default_size is not None:
            try:
                fonts.append(int(default_size.get(qn('w:val'))) * 10)
            except (ValueError, TypeError):
                return None
    # Complex-script size can exceed the Latin size inherited by python-docx.
    font_sources = [node, *(style.element for style in (*styles, *character_styles))]
    if defaults is not None:
        font_sources.append(defaults)
    try:
        fonts.extend(int(size.get(qn('w:val'))) * 10 for source in font_sources
                     for size in source.iter(qn('w:szCs')))
    except (ValueError, TypeError):
        return None
    if not fonts or max(fonts) > max_font or min(fonts) <= 0:
        return None
    font = max(fonts)
    # A short recognized title must fit on one line even with a conservative
    # per-character width. Stretched, raised, or lowered text is not proved.
    if len(paragraph.text) * font * 1.2 > available_width * max_lines:
        return None
    character_properties = [properties for run in paragraph.runs
                            for properties in run._r.findall(qn('w:rPr'))]
    character_properties += [style.element.rPr for style in (*styles, *character_styles)
                             if style.element.rPr is not None]
    if defaults is not None:
        default_rpr = defaults.find('./' + qn('w:rPrDefault') + '/' + qn('w:rPr'))
        if default_rpr is not None:
            character_properties.append(default_rpr)
    if any(item.tag in {qn('w:w'), qn('w:position'), qn('w:spacing')}
           for properties in character_properties for item in properties):
        return None
    paragraph_properties = [node.pPr] + [style.element.pPr for style in styles]
    for properties in (value for value in paragraph_properties if value is not None):
        numbering = properties.find(qn('w:numPr'))
        num_id = numbering.find(qn('w:numId')) if numbering is not None else None
        if (properties.find(qn('w:ind')) is not None or properties.find(qn('w:framePr')) is not None
                or (numbering is not None and (paragraph.text.strip() or num_id is None
                                               or num_id.get(qn('w:val')) != '0'))):
            return None
        spacing_node = properties.find(qn('w:spacing'))
        if spacing_node is not None and (any(spacing_node.get(qn('w:' + key)) in {'1', 'true', 'on'}
                                             for key in ('beforeAutospacing', 'afterAutospacing'))
                                         or any(spacing_node.get(qn('w:' + key)) is not None
                                                for key in ('beforeLines', 'afterLines'))):
            return None
    default_spacing = (defaults.find('./' + qn('w:pPrDefault') + '/' + qn('w:pPr') + '/' + qn('w:spacing'))
                       if defaults is not None else None)
    if defaults is not None and any(defaults.find('./' + qn('w:pPrDefault') + '/' + qn('w:pPr') + '/' + qn('w:' + name)) is not None
                                    for name in ('ind', 'numPr')):
        return None
    if default_spacing is not None and (any(default_spacing.get(qn('w:' + key)) in {'1', 'true', 'on'}
                                            for key in ('beforeAutospacing', 'afterAutospacing'))
                                        or any(default_spacing.get(qn('w:' + key)) is not None
                                               for key in ('beforeLines', 'afterLines'))):
        return None
    def spacing(name, default_name):
        value = next((getattr(form, name) for form in formats if getattr(form, name) is not None), None)
        if value is not None:
            return value.twips
        return int(default_spacing.get(qn('w:' + default_name), '0')) if default_spacing is not None else 0
    try:
        before, after = spacing('space_before', 'before'), spacing('space_after', 'after')
        if min(before, after) < 0:
            return None
        line = next((form.line_spacing for form in formats if form.line_spacing is not None), None)
        if line is None and default_spacing is not None and default_spacing.get(qn('w:line')):
            raw = int(default_spacing.get(qn('w:line')))
            rule = default_spacing.get(qn('w:lineRule'), 'auto')
            line = raw / 240 if rule == 'auto' else Twips(raw)
        if line is None:
            line_height = font * 2
        elif hasattr(line, 'twips'):
            line_height = max(font * 2, line.twips)
        else:
            line_height = font * 2 * max(1, float(line))
        return round(before + line_height * max_lines + after), font, round(line_height)
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None


def _heading_budget(document, root, available_width):
    result = _paragraph_budget(document, root.getprevious(), available_width)
    return result[0] if result is not None else None


def _picture_paragraph_budget(document, root, picture_height):
    """Bound the image paragraph's inherited line and after-spacing."""
    paragraph = Paragraph(root, document._body)
    styles, seen = [], set()
    style = paragraph.style
    while style is not None and style.style_id not in seen:
        styles.append(style)
        seen.add(style.style_id)
        style = style.base_style
    formats = [paragraph.paragraph_format, *(style.paragraph_format for style in styles)]
    if next((form.keep_with_next for form in formats if form.keep_with_next is not None), False):
        return None
    defaults = document.styles.element.find('./' + qn('w:docDefaults') + '/' + qn('w:pPrDefault') + '/' + qn('w:pPr') + '/' + qn('w:spacing'))
    properties = [root.pPr] + [style.element.pPr for style in styles]
    spacings = [value.find(qn('w:spacing')) for value in properties if value is not None]
    if defaults is not None:
        spacings.append(defaults)
    if any(value is not None and (any(value.get(qn('w:' + key)) in {'1', 'true', 'on'}
           for key in ('beforeAutospacing', 'afterAutospacing'))
           or any(value.get(qn('w:' + key)) is not None for key in ('beforeLines', 'afterLines')))
           for value in spacings):
        return None
    font_roots = [root, *(style.element for style in styles)]
    for run in paragraph.runs:
        character_style, visited = run.style, set()
        while character_style is not None and character_style.style_id not in visited:
            visited.add(character_style.style_id)
            font_roots.append(character_style.element)
            character_style = character_style.base_style
    font_defaults = document.styles.element.find('./' + qn('w:docDefaults') + '/' + qn('w:rPrDefault'))
    if font_defaults is not None:
        font_roots.append(font_defaults)
    try:
        font_sizes = [int(node.get(qn('w:val'))) * 10 for item in font_roots
                      for tag in (qn('w:sz'), qn('w:szCs')) for node in item.iter(tag)]
    except (ValueError, TypeError):
        return None
    if not font_sizes or max(font_sizes) * 2 > picture_height:
        return None
    try:
        after = next((form.space_after.twips for form in formats if form.space_after is not None), None)
        if after is None:
            after = int(defaults.get(qn('w:after'), '0')) if defaults is not None else 0
        line = next((form.line_spacing for form in formats if form.line_spacing is not None), None)
        if line is None and defaults is not None and defaults.get(qn('w:line')):
            if defaults.get(qn('w:lineRule'), 'auto') != 'auto':
                return None
            line = int(defaults.get(qn('w:line'))) / 240
        # Exact/at-least line boxes can position an inline image anywhere in
        # a larger retained frame. Do not infer their visual geometry.
        if hasattr(line, 'twips'):
            return None
        factor = float(line) if line is not None else 1.5
        if after < 0 or not 0 < factor <= 1.5:
            return None
        # An inline picture sits on the text baseline, so its line also needs
        # descent clearance. Reserve a full effective font size plus the
        # native technical-picture path's 60-twip rounding/geometry gap.
        return round(picture_height * max(1, factor) + max(font_sizes) + 60 + after)
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None


def _fit_picture_to_body(document, root, frame, extent, picture_width, picture_height, width, available):
    """Enlarge a simple current image without changing its pixels or crop."""
    transform = frame.find('.//' + qn('pic:spPr') + '/' + qn('a:xfrm'))
    inner = transform.find(qn('a:ext')) if transform is not None else None
    if (inner is None or any(transform.get(name) not in (None, '0', 'false')
                            for name in ('rot', 'flipH', 'flipV'))
            or next(frame.iter(qn('a:srcRect')), None) is not None
            or inner.get('cx') != extent.get('cx') or inner.get('cy') != extent.get('cy')):
        return picture_width, picture_height
    # Work in twips and reserve a tiny rounding gap at each edge. If any
    # inherited paragraph metric is unknown, leave the original dimensions.
    maximum = max(picture_width, width - 120)
    lo, hi = picture_width, maximum
    while lo < hi:
        candidate = (lo + hi + 1) // 2
        target_height = round(picture_height * candidate / picture_width)
        occupied = _picture_paragraph_budget(document, root, target_height)
        if occupied is not None and occupied <= available:
            lo = candidate
        else:
            hi = candidate - 1
    if lo <= picture_width:
        return picture_width, picture_height
    target_height = round(picture_height * lo / picture_width)
    for item in (extent, inner):
        item.set('cx', str(lo * 635))
        item.set('cy', str(target_height * 635))
    return lo, target_height


def _unbounded_picture_effects(frame):
    """Unknown offsets or effects make the visible image bounds uncertain."""
    effect_extent = frame.find(qn('wp:effectExtent'))
    if effect_extent is not None:
        try:
            if any(int(effect_extent.get(side, '0')) != 0 for side in ('l', 't', 'r', 'b')):
                return True
        except (TypeError, ValueError):
            return True
    transform = frame.find('.//' + qn('pic:spPr') + '/' + qn('a:xfrm'))
    offset = transform.find(qn('a:off')) if transform is not None else None
    if offset is not None:
        try:
            if any(int(offset.get(axis, '0')) != 0 for axis in ('x', 'y')):
                return True
        except (TypeError, ValueError):
            return True
    properties = frame.find('.//' + qn('pic:spPr'))
    if properties is not None:
        effects = properties.find(qn('a:effectLst'))
        if (effects is not None and len(effects)) or properties.find(qn('a:effectDag')) is not None:
            return True
    return False


def _center_isolated_landscape_chart(document, plan, root):
    """Fit one current chart on its own landscape page after a section break.

    A section-start paragraph can ignore space-before, so a measured empty
    line is used for vertical positioning. Other content, uncertain section
    starts and complicated picture geometry retain their existing layout.
    """
    if root.tag != qn('w:p') or root.getparent() is not document.element.body:
        return False
    # A spacer before a chart that starts a new page would be stranded on the
    # preceding page. Preserve the authored break instead of inserting one.
    if _effective_page_break_before(document, root):
        return False
    previous, following = root.getprevious(), root.getnext()
    if (previous is None or previous.tag != qn('w:p')
            or previous.find('./' + qn('w:pPr') + '/' + qn('w:sectPr')) is None
            or following is None or not _active_page_break(following)
            or following.find('.//' + qn('w:sectPr')) is not None
            or root.find('.//' + qn('w:sectPr')) is not None):
        return False
    section = _emitted_section_properties(root)
    kind = section.find(qn('w:type')) if section is not None else None
    if section is None or (kind is not None and kind.get(qn('w:val')) != 'nextPage'):
        return False
    geometry = _geometry(plan, root)
    if geometry is None or geometry[0] <= geometry[1]:
        return False
    if (any((item.text or '').strip() for item in root.iter(qn('w:t')))
            or any(item.tag in _NONEMPTY - {qn('w:drawing')} or item.tag == qn('w:br')
                   for item in root.iter())
            or root.pPr is not None and root.pPr.find(qn('w:ind')) is not None):
        return False
    frames = list(root.iter(qn('wp:inline')))
    if (len(frames) != 1 or next(root.iter(qn('wp:anchor')), None) is not None
            or len(list(root.iter(qn('a:blip')))) != 1
            or _unbounded_picture_effects(frames[0])
            or next(frames[0].iter(qn('a:srcRect')), None) is not None):
        return False
    extent = frames[0].find(qn('wp:extent'))
    transform = frames[0].find('.//' + qn('pic:spPr') + '/' + qn('a:xfrm'))
    inner = transform.find(qn('a:ext')) if transform is not None else None
    if (extent is None or inner is None
            or any(transform.get(name) not in (None, '0', 'false') for name in ('rot', 'flipH', 'flipV'))
            or inner.get('cx') != extent.get('cx') or inner.get('cy') != extent.get('cy')):
        return False
    try:
        picture_width, picture_height = int(extent.get('cx')) // 635, int(extent.get('cy')) // 635
        margin = section.find(qn('w:pgMar'))
        header = int(margin.get(qn('w:header'), '0'))
        footer = int(margin.get(qn('w:footer'), '0'))
    except (TypeError, ValueError, AttributeError):
        return False
    width, height, left, right, top, bottom = geometry
    if min(picture_width, picture_height) <= 0 or picture_width < 1.3 * picture_height:
        return False
    safe_top, safe_bottom = max(1440, top, header + 280), max(1440, bottom, footer + 200)
    usable_height = height - safe_top - safe_bottom
    # Leave room for the renderer's inline paragraph mark. A picture exactly
    # as wide as its paragraph can be displaced even with centered indents.
    target_width = min(width - 1840, usable_height * picture_width // picture_height)
    if usable_height <= 0 or target_width < picture_width:
        return False
    target_height = round(picture_height * target_width / picture_width)
    occupied = _picture_paragraph_budget(document, root, target_height)
    if occupied is None:
        return False
    # A section may inherit the previous section's header. The renderer can
    # reserve a line for that header; without a header, subtracting that line
    # unnecessarily moves the picture upward. Keep a small baseline allowance
    # in either case, and still use the full paragraph budget for fit checks.
    sections = [item._sectPr for item in document.sections]
    try:
        index = sections.index(section)
    except ValueError:
        return False
    has_header = any(item.find(qn('w:headerReference')) is not None for item in sections[:index + 1])
    header_allowance = occupied - target_height if has_header else 0
    padding = (height - target_height) // 2 - top - header_allowance - 40
    if padding < 20 or padding + occupied > height - top - bottom:
        return False
    for item in (extent, inner):
        item.set('cx', str(target_width * 635))
        item.set('cy', str(target_height * 635))
    paragraph = Paragraph(root, document._body)
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    # Center on the physical page while retaining equal half-inch edge gaps.
    paragraph.paragraph_format.left_indent = Twips(720 - left)
    paragraph.paragraph_format.right_indent = Twips(720 - right)
    paragraph.paragraph_format.first_line_indent = Twips(0)
    paragraph.paragraph_format.space_before = Twips(0)
    spacer = OxmlElement('w:p')
    properties, spacing = OxmlElement('w:pPr'), OxmlElement('w:spacing')
    for name, value in {'before': '0', 'after': '0', 'line': str(padding), 'lineRule': 'exact'}.items():
        spacing.set(qn('w:' + name), value)
    properties.append(spacing)
    spacer.append(properties)
    root.addprevious(spacer)
    if callable(getattr(plan, 'assigned', None)):
        plan.assigned(spacer, root)
    return True


def _center_chart(document, plan, root, *, enlarge=False):
    if root.tag != qn('w:p') or root.find('.//' + qn('w:sectPr')) is not None:
        return
    if any((item.text or '').strip() for item in root.iter(qn('w:t'))):
        return
    frames = list(root.iter(qn('wp:inline')))
    if (len(frames) != 1 or next(root.iter(qn('wp:anchor')), None) is not None
            or len(list(root.iter(qn('a:blip')))) != 1
            or any(item.tag in _NONEMPTY - {qn('w:drawing')} or item.tag == qn('w:br')
                   for item in root.iter()) or not _page_end_after(root)):
        return
    titled = _chart_start(root)
    if titled is None:
        return
    geometry = _geometry(plan, root)
    extent = frames[0].find(qn('wp:extent'))
    if geometry is None or extent is None or _unbounded_picture_effects(frames[0]):
        return
    try:
        picture_width, picture_height = int(extent.get('cx')) // 635, int(extent.get('cy')) // 635
    except (ValueError, TypeError):
        return
    width, height, left, right, top, bottom = geometry
    heading = _heading_budget(document, root, width - left - right) if titled else 0
    if heading is None:
        return
    occupied = _picture_paragraph_budget(document, root, picture_height)
    if occupied is None:
        return
    available = height - top - bottom - heading
    if (min(picture_width, picture_height) <= 0
            or picture_width > width - left - right or occupied > available):
        return
    if enlarge:
        picture_width, picture_height = _fit_picture_to_body(
            document, root, frames[0], extent, picture_width, picture_height,
            width - left - right, available)
        occupied = _picture_paragraph_budget(document, root, picture_height)
    before = max(0, min((height - top - bottom - picture_height) // 2 - heading,
                        available - occupied))
    paragraph = Paragraph(root, document._body)
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    paragraph.paragraph_format.left_indent = Twips(0)
    paragraph.paragraph_format.right_indent = Twips(0)
    paragraph.paragraph_format.first_line_indent = Twips(0)
    paragraph.paragraph_format.space_before = Twips(before)


def _safe_generic_table_styles(styles):
    """Accept only the built-in table's simple color/bold and line rules."""
    for style in styles:
        if next(style.iter(qn('w:trPr')), None) is not None:
            return False
        for properties in style.iter(qn('w:tcPr')):
            if any(child.tag not in {qn('w:tcBorders'), qn('w:tcMar'), qn('w:shd')}
                   for child in properties):
                return False
        for properties in style.iter(qn('w:tblPr')):
            if any(child.tag not in {qn('w:tblStyleRowBandSize'), qn('w:tblStyleColBandSize'),
                                     qn('w:tblInd'), qn('w:tblBorders'), qn('w:tblCellMar')}
                   for child in properties):
                return False
            for indent in properties.findall(qn('w:tblInd')):
                if indent.get(qn('w:type'), 'dxa') != 'dxa' or indent.get(qn('w:w'), '0') != '0':
                    return False
        for name in ('tblBorders', 'tcBorders'):
            for borders in style.iter(qn('w:' + name)):
                if any(border.get(qn('w:space'), '0') != '0' for border in borders):
                    return False
        for properties in style.iter(qn('w:pPr')):
            for child in properties:
                if child.tag != qn('w:spacing'):
                    return False
                permitted = {qn('w:before'), qn('w:after'), qn('w:line'), qn('w:lineRule')}
                if any(key not in permitted for key in child.attrib):
                    return False
                try:
                    if (int(child.get(qn('w:before'), '0')) != 0
                            or int(child.get(qn('w:after'), '0')) != 0
                            or not 0 < int(child.get(qn('w:line'), '240')) <= 240
                            or child.get(qn('w:lineRule'), 'auto') != 'auto'):
                        return False
                except ValueError:
                    return False
        for properties in style.iter(qn('w:rPr')):
            if any(child.tag not in {qn('w:color'), qn('w:b'), qn('w:bCs')}
                   for child in properties):
                return False
    return True


def _bounded_contact_height(document, table, rows, widths, geometry, *,
                            generic=False, heading=0):
    """Refuse unknown styles or content that may exceed the printable page."""
    style = Table(table, document._body).style
    styles, seen = [], set()
    while style is not None and style.style_id not in seen:
        styles.append(style.element)
        seen.add(style.style_id)
        style = style.base_style
    # Conditional table styles can change individual rows' fonts or spacing.
    if generic and not _safe_generic_table_styles(styles):
        return False
    if not generic and any(next(item.iter(tag), None) is not None for item in styles
                           for tag in (qn('w:pPr'), qn('w:rPr'), qn('w:tblStylePr'), qn('w:tblCellSpacing'))):
        return False
    roots = [table, *styles]
    if any(next(item.iter(qn('w:tblCellSpacing')), None) is not None for item in roots):
        return False
    margin_bound = 180
    for item in roots:
        for tag in (qn('w:tcMar'), qn('w:tblCellMar')):
            for margins in item.iter(tag):
                for side in margins:
                    try:
                        value = int(side.get(qn('w:w')))
                        if side.get(qn('w:type'), 'dxa') != 'dxa' or not 0 <= value <= 360:
                            return False
                        margin_bound = max(margin_bound, value)
                    except (ValueError, TypeError):
                        return False
        for tag in (qn('w:tblBorders'), qn('w:tcBorders')):
            for borders in item.iter(tag):
                for border in borders:
                    try:
                        if int(border.get(qn('w:sz'), '0')) > 16:
                            return False
                    except ValueError:
                        return False
    total = 0
    for row in rows:
        heights = []
        for index, cell in enumerate(row.findall(qn('w:tc'))):
            if next(cell.iter(qn('w:textDirection')), None) is not None:
                return False
            paragraph = cell.find(qn('w:p'))
            metrics = _paragraph_budget(document, paragraph, 1_000_000)
            if metrics is None:
                return False
            one_line, font, line_height = metrics
            available_width = widths[index] - 2 * margin_bound
            if available_width <= 0:
                return False
            text_length = sum(len(item.text or '') for item in paragraph.iter(qn('w:t')))
            # The built-in table has an independently checked simple style
            # and explicit small fonts. Native designs retain their stricter
            # multiplier for unknown font and spacing conventions.
            text = ''.join(item.text or '' for item in paragraph.iter(qn('w:t')))
            # The built-in Calibri table is generated from plain text. A
            # 1.75-em bound per ASCII glyph still allows generous wrapping;
            # unknown fonts and non-ASCII characters use the larger bound.
            factor = (1.75 if generic and text.isascii()
                      and document.styles['Normal'].font.name == 'Calibri'
                      else 2 if generic else 4)
            lines = max(1, ceil(factor * text_length * font / available_width))
            heights.append(lines * line_height + one_line - line_height + 2 * margin_bound)
        row_height = max(heights)
        for height in row.iter(qn('w:trHeight')):
            row_height = max(row_height, int(height.get(qn('w:val'))))
        total += row_height
    # A margin-anchored table is centered inside the finalized body rectangle.
    return total <= geometry[1] - geometry[4] - geometry[5] - 2 * heading


def _stretch_simple_table(table, props, columns, rows, widths, body_width):
    """Expand a uniform proved grid, preserving row text and column proportions."""
    target = body_width - 120  # small edge gap for borders and rounding
    if target <= sum(widths):
        return
    layout = props.find(qn('w:tblLayout'))
    table_width = props.find(qn('w:tblW'))
    if (layout is not None and layout.get(qn('w:type')) != 'fixed'
            or table_width is None or table_width.get(qn('w:type')) not in ('auto', 'dxa')):
        return
    cells = []
    for row in rows:
        row_cells = row.findall(qn('w:tc'))
        for index, cell in enumerate(row_cells):
            cell_props = cell.find(qn('w:tcPr'))
            cell_width = cell_props.find(qn('w:tcW')) if cell_props is not None else None
            try:
                if (cell_width is None or cell_width.get(qn('w:type')) != 'dxa'
                        or int(cell_width.get(qn('w:w'))) != widths[index]):
                    return
            except (TypeError, ValueError):
                return
            cells.append((index, cell_width))
    original = sum(widths)
    adjusted = [target * width // original for width in widths]
    adjusted[-1] += target - sum(adjusted)
    for column, width in zip(columns, adjusted):
        column.set(qn('w:w'), str(width))
    for index, cell_width in cells:
        cell_width.set(qn('w:w'), str(adjusted[index]))
    table_width.set(qn('w:type'), 'dxa')
    table_width.set(qn('w:w'), str(target))
    if layout is None:
        layout = OxmlElement('w:tblLayout')
        layout.set(qn('w:type'), 'fixed')
        later = {qn('w:' + name) for name in ('tblCellMar', 'tblLook', 'tblCaption', 'tblDescription', 'tblPrChange')}
        index = next((i for i, child in enumerate(props) if child.tag in later), len(props))
        props.insert(index, layout)


def _proved_table_widths(props, rows, widths, body_width):
    """Reject conflicting grid, cell or table widths before floating."""
    table_width = props.find(qn('w:tblW'))
    if table_width is None or table_width.get(qn('w:type')) not in ('auto', 'dxa'):
        return False
    try:
        declared = int(table_width.get(qn('w:w'), '0'))
        if declared < 0 or table_width.get(qn('w:type')) == 'dxa' and declared > body_width:
            return False
        indent = props.find(qn('w:tblInd'))
        if indent is not None and (indent.get(qn('w:type'), 'dxa') != 'dxa'
                                   or int(indent.get(qn('w:w'), '0')) != 0):
            return False
        for row in rows:
            for index, cell in enumerate(row.findall(qn('w:tc'))):
                cell_props = cell.find(qn('w:tcPr'))
                cell_width = cell_props.find(qn('w:tcW')) if cell_props is not None else None
                if (cell_width is None or cell_width.get(qn('w:type')) != 'dxa'
                        or int(cell_width.get(qn('w:w'))) != widths[index]):
                    return False
    except (TypeError, ValueError, IndexError):
        return False
    return True


def _widen_flowing_contact_table(document, table, props, columns, rows, widths, body_width):
    """Widen only a simple fixed grid; keep unproved long tables in page flow."""
    layout = props.find(qn('w:tblLayout'))
    declared = props.find(qn('w:tblW'))
    alignment = props.find(qn('w:jc'))
    if (layout is None or layout.get(qn('w:type')) != 'fixed'
            or declared is None
            or (declared.get(qn('w:type')) == 'dxa'
                and declared.get(qn('w:w')) != str(sum(widths)))
            or (alignment is not None and alignment.get(qn('w:val')) != 'center')
            or body_width - 120 <= sum(widths)):
        return
    if any(next(table.iter(qn('w:' + name)), None) is not None for name in (
            'tblCellSpacing', 'bidiVisual', 'tblOverlap', 'tblPrEx',
            'gridBefore', 'gridAfter', 'wBefore', 'wAfter')):
        return
    style = Table(table, document._body).style
    styles, seen = [], set()
    while style is not None and style.style_id not in seen:
        styles.append(style.element)
        seen.add(style.style_id)
        style = style.base_style
    if style is not None or not _safe_generic_table_styles(styles):
        return
    for root in (table, *styles):
        for name in ('tblBorders', 'tcBorders'):
            for borders in root.iter(qn('w:' + name)):
                try:
                    if any(border.get(qn('w:space'), '0') != '0'
                           or not 0 <= int(border.get(qn('w:sz'), '0')) <= 16
                           for border in borders):
                        return
                except ValueError:
                    return
    _stretch_simple_table(table, props, columns, rows, widths, body_width)
    Table(table, document._body).alignment = WD_TABLE_ALIGNMENT.CENTER


def _center_contact_table(document, plan, table):
    """Balance a proved isolated table without disturbing uncertain page flow."""
    if table.tag != qn('w:tbl') or not _page_end_after(table):
        return
    separator = table.getprevious()
    if (separator is None or not _empty_paragraph(separator) or not _active_page_break(separator)
            or separator.find('.//' + qn('w:sectPr')) is not None):
        return
    props, grid = table.find(qn('w:tblPr')), table.find(qn('w:tblGrid'))
    geometry = _geometry(plan, table)
    if props is None or grid is None or geometry is None or props.find(qn('w:tblpPr')) is not None:
        return
    rows = table.findall(qn('w:tr'))
    columns = grid.findall(qn('w:gridCol'))
    if not 2 <= len(rows) <= 50 or not 3 <= len(columns) <= 6:
        return
    try:
        widths = [int(column.get(qn('w:w'))) for column in columns]
    except (ValueError, TypeError):
        return
    if min(widths) < 1200 or sum(widths) > geometry[0] - geometry[2] - geometry[3]:
        return
    if (next(table.iter(qn('w:vMerge')), None) is not None
            or next(table.iter(qn('w:gridSpan')), None) is not None):
        return
    for row in rows:
        cells = row.findall(qn('w:tc'))
        if len(cells) != len(columns):
            return
        for cell in cells:
            paragraphs = cell.findall(qn('w:p'))
            if len(paragraphs) != 1 or cell.find(qn('w:tbl')) is not None:
                return
            if any(item.tag in _NONEMPTY or item.tag == qn('w:br') for item in cell.iter()):
                return
            if sum(len(item.text or '') for item in cell.iter(qn('w:t'))) > 40:
                return
            for size in cell.iter(qn('w:sz')):
                try:
                    if int(size.get(qn('w:val'))) > 28:
                        return
                except (ValueError, TypeError):
                    return
        for row_height in row.iter(qn('w:trHeight')):
            try:
                if int(row_height.get(qn('w:val'))) > 700:
                    return
            except (ValueError, TypeError):
                return
    body_width = geometry[0] - geometry[2] - geometry[3]
    if not _proved_table_widths(props, rows, widths, body_width):
        return
    if len(rows) > 6 or not _bounded_contact_height(document, table, rows, widths, geometry):
        _widen_flowing_contact_table(document, table, props, columns, rows, widths, body_width)
        return
    _stretch_simple_table(table, props, columns, rows, widths, body_width)
    placement = OxmlElement('w:tblpPr')
    for name, value in {'vertAnchor': 'margin', 'horzAnchor': 'margin',
                        'tblpXSpec': 'center', 'tblpYSpec': 'center'}.items():
        placement.set(qn('w:' + name), value)
    style = props.find(qn('w:tblStyle'))
    props.insert(props.index(style) + 1 if style is not None else 0, placement)


def balance_organization(document, plan, diagrams, tables, *, fit=(), landscape_charts=()):
    """Apply only to exact current nodes that survived report assembly."""
    body = document.element.body
    fit_nodes, landscape_nodes = set(fit), set(landscape_charts)
    for root in dict.fromkeys(diagrams):
        if root.getparent() is body:
            if root in landscape_nodes and root.tag == qn('w:p') and _effective_page_break_before(document, root):
                geometry = _geometry(plan, root)
                if geometry is not None and geometry[0] > geometry[1]:
                    continue
            if root in landscape_nodes and _center_isolated_landscape_chart(document, plan, root):
                continue
            _center_chart(document, plan, root, enlarge=root in fit_nodes)
    for table in dict.fromkeys(tables):
        if table.getparent() is body:
            _center_contact_table(document, plan, table)
