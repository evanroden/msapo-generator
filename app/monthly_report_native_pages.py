"""Bounded reflow of replaced content; unchanged source pages are not a template.

A Word section is the geometry boundary, not necessarily one page. Only pages
whose old payload was entirely replaced can lose their old empty scaffolding.
Native dividers and independently proved current source payloads are protected.
"""
from copy import deepcopy
from dataclasses import dataclass

from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.text.paragraph import Paragraph


@dataclass(frozen=True)
class PageRegion:
    properties: object
    original_properties: object
    protected: bool
    split: bool = False


def _boundary(element):
    return element if element.tag == qn('w:sectPr') else element.find('.//' + qn('w:sectPr'))


def _effective(properties, inherited):
    result = deepcopy(properties)
    present = {(n.tag, n.get(qn('w:type'), 'default')) for n in result
               if n.tag in (qn('w:headerReference'), qn('w:footerReference'))}
    for key, node in inherited.items():
        if key not in present:
            result.insert(0, deepcopy(node))
    for node in result:
        if node.tag in (qn('w:headerReference'), qn('w:footerReference')):
            inherited[(node.tag, node.get(qn('w:type'), 'default'))] = deepcopy(node)
    return result


class NativePages:
    """Keep emission accounting beside the original physical section geometry."""

    def __init__(self, body, original, section_by_pos, headings, unchanged_positions, *, fresh=False, source_header_scope=None):
        from app.monthly_report_import import _is_native_divider_background, _text
        self.body, self.fresh = body, fresh
        self.owner, self.live, self.kinds, self.regions = {}, set(), {}, []
        self.logical_owner = {node: section_by_pos.get(i + 1) for i, node in enumerate(original)}
        self.source_positions = {node: i for i, node in enumerate(original, 1)}
        self.source_word_sections = []
        self.source_header_scope = source_header_scope
        self.reserved_source_sections = set()
        self.support = set()
        # Keep identity and origin of separators invented by this render. A
        # later heading removal may otherwise leave an empty first page, but
        # an original Word section boundary is never disposable on that basis.
        self.reflow_boundaries = {}
        self.headings = {original[p - 1] for p in headings}
        divider_sections = {section_by_pos.get(p) for p in headings
                            if _is_native_divider_background(original[p - 1], _text(original[p - 1]))}
        self.redundant_headings = {original[p - 1] for p in headings
                                  if section_by_pos.get(p) in divider_sections
                                  and not _is_native_divider_background(original[p - 1], _text(original[p - 1]))}
        inherited, start, word_section = {}, 0, 0
        for end, element in enumerate(original):
            properties = _boundary(element)
            if properties is None:
                continue
            word_section += 1
            original_properties = deepcopy(properties)
            properties = _effective(properties, inherited)
            indices = list(range(start, end + 1))
            unchanged = any(i + 1 in unchanged_positions for i in indices)
            cover = any(section_by_pos.get(i + 1) == 'cover' for i in indices)
            art_positions = [i for i in indices if _is_native_divider_background(original[i], _text(original[i]))]
            cuts = art_positions + [i for i in indices if i > start and i + 1 in headings
                                    and section_by_pos.get(i + 1) != section_by_pos.get(i)]
            # A verified source-header scope pins the original physical Word
            # sections, even where Water and the next divider share one section.
            # Do not invent an extra header route when replacing old payload.
            # Unscoped legacy layouts retain the prior reflow behavior.
            preserve_section = unchanged or cover or source_header_scope is not None
            boundaries = sorted(set([start, end + 1] + ([] if preserve_section else cuts)))
            for left, right in zip(boundaries, boundaries[1:]):
                nodes = original[left:right]
                logical = {section_by_pos.get(i + 1) for i in range(left, right) if original[i].tag != qn('w:sectPr')}
                divider = any(i in art_positions for i in range(left, right))
                region = len(self.regions)
                self.source_word_sections.append(word_section)
                self.regions.append(PageRegion(properties, original_properties, unchanged or cover or divider or len(logical) > 1,
                                               split=len(boundaries) > 2))
                for node in nodes:
                    self.owner[node] = region
            start = end + 1

    def _root(self, element):
        while element is not None and element.getparent() is not self.body:
            element = element.getparent()
        return element

    def emitted(self, element, origin=None, *, kind='text'):
        root = self._root(element)
        source = self._root(origin) if origin is not None else root
        if root is None:
            return
        if root not in self.owner and source in self.owner:
            self.owner[root] = self.owner[source]
        if source in self.logical_owner:
            self.logical_owner[root] = self.logical_owner[source]
        self.live.add(root)
        self.kinds[root] = kind

    def assigned(self, element, origin):
        root, source = self._root(element), self._root(origin)
        if root is not None and source in self.owner:
            self.owner[root] = self.owner[source]
            self.logical_owner[root] = self.logical_owner.get(source)

    def trailing_picture_space(self, document, origin):
        """Reserve retained empty paragraphs through their next page boundary.

        Source paragraphs are not removed, moved or reinterpreted as consent.
        This only budgets space for a new final document-page picture. Unknown
        markup stops the scan rather than claiming it is disposable scaffolding.
        """
        total = 0
        node = origin.getnext()
        allowed = {qn('w:p'), qn('w:pPr'), qn('w:r'), qn('w:rPr'), qn('w:t'), qn('w:br')}
        while node is not None and node.tag == qn('w:p'):
            if any((text.text or '').strip() for text in node.iter(qn('w:t'))):
                break
            if node.find('.//' + qn('w:sectPr')) is not None:
                break
            # Formatting subtrees may contain font/spacing values, but unknown
            # content (fields/bookmarks/artwork) is not an empty paragraph.
            content = [child for child in node.iter()
                       if not any(parent.tag in (qn('w:pPr'), qn('w:rPr'))
                                  for parent in child.iterancestors())]
            if any(child.tag not in allowed for child in content):
                break
            paragraph = Paragraph(node, document._body)
            styles, seen_styles = [], set()
            style = paragraph.style
            while style is not None and style.style_id not in seen_styles:
                seen_styles.add(style.style_id)
                styles.append(style)
                style = style.base_style
            formats = [paragraph.paragraph_format, *(style.paragraph_format for style in styles)]
            page_break = next((form.page_break_before for form in formats
                               if form.page_break_before is not None), False)
            if page_break:
                break  # This paragraph already belongs to the next page.
            def spacing(name):
                return next((int(value.twips) for form in formats
                             if (value := getattr(form, name)) is not None), 0)
            sizes = [run.font.size.twips for run in paragraph.runs if run.font.size is not None]
            sizes += [style.font.size.twips for style in styles if style.font.size is not None]
            # Budget the effective paragraph line height plus its inherited
            # spacing. A single empty line still occupies a Word line box.
            line = next((form.line_spacing for form in formats if form.line_spacing is not None), 1.2)
            line_height = (int(line.twips) if hasattr(line, 'twips')
                           else round(max(sizes, default=220) * max(1.2, float(line))))
            total += line_height + spacing('space_before') + spacing('space_after')
            if any(br.get(qn('w:type')) == 'page' for br in node.iter(qn('w:br'))):
                break
            node = node.getnext()
        return total

    def technical_picture(self, document, origin, raw, *, new_page=False, caption=False, tail_space=0, minimum_width=0):
        """New chart/evidence pages contain all pixels, never a photo's crop."""
        from app.monthly_report_docx import _fit_picture
        root = self._root(origin)
        region = self.owner.get(root)
        properties = self.regions[region].properties if region is not None else document.sections[-1]._sectPr
        size = properties.find(qn('w:pgSz'))
        margin = properties.find(qn('w:pgMar'))
        def value(node, key, default):
            return int(node.get(qn('w:' + key), str(default))) if node is not None else default
        width = value(size, 'w', 12240) - value(margin, 'left', 720) - value(margin, 'right', 720)
        if width < minimum_width:
            raise ValueError('The native source-page area is too narrow for its caption. Use a wider report-page section.')
        top, bottom = value(margin, 'top', 720), value(margin, 'bottom', 720)
        clearance = max(0, value(margin, 'header', 0) + 280 - top)
        height = value(size, 'h', 15840) - top - max(bottom, value(margin, 'footer', 0) + 200) - clearance - 60
        if caption:
            height -= 480
        height -= tail_space
        if min(width, height) <= 0:
            raise ValueError('The native page has no usable picture area. Check the master page margins.')
        element = OxmlElement('w:p')
        paragraph = Paragraph(element, document._body)
        paragraph.paragraph_format.alignment = 1
        paragraph.paragraph_format.space_before = Pt(clearance / 20)
        paragraph.paragraph_format.space_after = Pt(0)
        paragraph.paragraph_format.line_spacing = 1
        paragraph.paragraph_format.page_break_before = new_page
        _fit_picture(paragraph.add_run(), raw, width / 1440, height / 1440)
        return element

    def finish(self, *, document=None):
        """Remove obsolete scaffolding only with positive replacement evidence."""
        from app.monthly_report_import import _text
        contents = [[] for _ in self.regions]
        for node in self.body:
            if node.tag == qn('w:sectPr'):
                continue
            region = self.owner.get(node)
            if region is None:
                # Unknown insertion must not be silently discarded or relocated.
                return
            contents[region].append(node)
        output, changed = [], False
        for region, nodes in zip(self.regions, contents):
            if not nodes:
                continue
            rewrite = not region.protected and (self.fresh or any(node in self.live for node in nodes))
            if rewrite:
                current = any(node in self.live for node in nodes)
                kept = [node for node in nodes if node in self.live or (node in self.headings and (current or node not in self.redundant_headings))
                        or (current and node in self.support)]
                changed = True
                for node in kept:
                    for properties in list(node.iter(qn('w:sectPr'))):
                        properties.getparent().remove(properties)
                    if self.kinds.get(node) != 'picture':
                        # These breaks/spacing belonged to the discarded payload,
                        # not the new text. Picture page breaks are authored here.
                        for br in list(node.iter(qn('w:br'))):
                            if br.get(qn('w:type')) in ('page', 'column'):
                                br.getparent().remove(br)
                        if node.tag == qn('w:p'):
                            properties = node.get_or_add_pPr()
                            for tag in ('pageBreakBefore', 'keepNext', 'spacing'):
                                if tag == 'keepNext' and self.kinds.get(node) == 'table-title':
                                    continue  # Generated year labels belong to their matrix.
                                for item in list(properties.findall(qn('w:' + tag))):
                                    properties.remove(item)
                            spacing = OxmlElement('w:spacing')
                            spacing.set(qn('w:before'), '0'); spacing.set(qn('w:after'), '80')
                            properties.append(spacing)
                nodes = kept
            if nodes:
                output.append((region, nodes, rewrite))
        if not changed or not output:
            return
        for node in list(self.body):
            self.body.remove(node)
        inherited = {}
        for index, (region, nodes, rewrite) in enumerate(output):
            terminal = index == len(output) - 1
            properties = deepcopy(region.original_properties)
            present = {(n.tag, n.get(qn('w:type'), 'default')) for n in properties}
            for node in region.properties:
                if node.tag not in (qn('w:headerReference'), qn('w:footerReference')):
                    continue
                key = (node.tag, node.get(qn('w:type'), 'default'))
                if key not in present and inherited.get(key) != node.get(qn('r:id')):
                    properties.insert(0, deepcopy(node))
                inherited[key] = node.get(qn('r:id'))
            if document is not None and rewrite and any(self.kinds.get(node) in {'text', 'table-title'} for node in nodes):
                if self.source_header_scope is None:
                    from app.monthly_report_native_text import reserve_running_header
                    reserve_running_header(document, properties)
                else:
                    source = self.source_word_sections[self.regions.index(region)]
                    scope = self.source_header_scope
                    if source not in scope.source_word_sections:
                        raise ValueError('Rewritten text has no verified source header scope.')
                    top = scope.reserved_top_margins[scope.source_word_sections.index(source)]
                    if top is not None:
                        properties.find(qn('w:pgMar')).set(qn('w:top'), top)
                    self.reserved_source_sections.add(source)
            # At an artificial split, the retained divider still starts a page.
            if region.split:
                kind = properties.find(qn('w:type'))
                if kind is not None:
                    kind.set(qn('w:val'), 'nextPage')
            boundaries = [boundary for node in nodes if (boundary := _boundary(node)) is not None]
            if rewrite or terminal:
                for boundary in boundaries:
                    boundary.getparent().remove(boundary)
            for node in nodes:
                self.body.append(node)
            if terminal:
                self.body.append(properties)
                self.owner[properties] = self.regions.index(region)
            elif not rewrite and boundaries:
                # Only newly adjacent inherited chrome needs materializing.
                actual = boundaries[-1]
                present = {(n.tag, n.get(qn('w:type'), 'default')) for n in actual}
                for node in properties:
                    key = (node.tag, node.get(qn('w:type'), 'default'))
                    if node.tag in (qn('w:headerReference'), qn('w:footerReference')) and key not in present:
                        actual.insert(0, deepcopy(node))
            else:
                paragraph = OxmlElement('w:p'); ppr = OxmlElement('w:pPr')
                spacing = OxmlElement('w:spacing')
                for key, value in {'before':'0', 'after':'0', 'line':'20', 'lineRule':'exact'}.items():
                    spacing.set(qn('w:' + key), value)
                ppr.append(spacing); ppr.append(properties); paragraph.append(ppr)
                self.body.append(paragraph)
                self.owner[paragraph] = self.regions.index(region)
                # The reflow separator closes the preceding logical content.
                # Without this ownership a later report-only omission retains
                # the empty boundary and may print a blank section page.
                self.logical_owner[paragraph] = self.logical_owner.get(nodes[-1])
                self.reflow_boundaries[paragraph] = (self.regions.index(region), nodes[-1])
