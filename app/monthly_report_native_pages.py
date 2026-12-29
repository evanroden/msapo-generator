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
    divider: bool = False  # Holds a full-page section divider.
    ordinary: bool = False  # Holds a section's own words, tables or pictures.


def _boundary(element):
    return element if element.tag == qn('w:sectPr') else element.find('.//' + qn('w:sectPr'))


def _flatten(paragraph):
    """Take away this paragraph's visible height."""
    properties = paragraph.get_or_add_pPr()
    properties._remove_spacing()
    spacing = properties.get_or_add_spacing()
    for key, value in {'before': '0', 'after': '0', 'line': '20', 'lineRule': 'exact'}.items():
        spacing.set(qn('w:' + key), value)
    return paragraph


def _flat_paragraph():
    """A paragraph with no visible height."""
    return _flatten(OxmlElement('w:p'))


def boundary_paragraph(properties):
    """A paragraph with no visible height that only closes a Word section."""
    paragraph = _flat_paragraph()
    paragraph.pPr.append(properties)
    return paragraph


def page_start():
    """A paragraph with no visible height that only starts a page."""
    paragraph = _flat_paragraph()
    paragraph.pPr.get_or_add_pageBreakBefore()
    return paragraph


def _prints(child):
    return (child.tag in (qn('w:drawing'), qn('w:pict'), qn('w:object'))
            or (child.tag == qn('w:t') and bool((child.text or '').strip())))


def _page_turn(child):
    return (child.tag == qn('w:pageBreakBefore') and child.get(qn('w:val'), '1').lower() not in ('0', 'false', 'off')
            or child.tag == qn('w:br') and child.get(qn('w:type')) == 'page')


def _blank(node):
    """An empty paragraph, section settings or a bookmark: nothing prints, though a page may start."""
    return not any(child.tag == qn('w:tbl') or _prints(child) for child in node.iter())


def blank_above(units, section_by_position):
    """Each section's blank lines above its title that have a Word section to themselves, by position."""
    found, above, blank = {}, [], False
    for position, unit in enumerate(units, 1):
        section = section_by_position.get(position)
        if section != section_by_position.get(position - 1, section):
            if blank:
                found.setdefault(section, []).extend(above)
            above = []
        above.append(position)
        blank = blank and _blank(unit)
        if _boundary(unit) is not None:
            above, blank = above if blank else [], True
    return found


def turns_page(node):
    return any(map(_page_turn, node.iter()))


def _outer_turns(node, step=1):
    """The page breaks before anything this paragraph or table prints, or after it (-1)."""
    turns = []
    for child in list(node.iter())[::step]:
        if _prints(child):
            break
        if _page_turn(child):
            turns.append(child)
    return turns


def opens_page(node):
    return bool(_outer_turns(node))


def _drop_turns(node, step=1):
    for turn in _outer_turns(node, step):
        turn.getparent().remove(turn)


def _sequence(node):
    """Whether each thing in this node prints or ends a page, in order."""
    sequence = [_prints(child) for child in node.iter() if _prints(child) or _page_turn(child)]
    return sequence if _boundary(node) is None else [*sequence, False]


def _begins_page(properties):
    """Whether a Word section with these settings starts on a new page."""
    kind = properties.find(qn('w:type'))
    return kind is None or kind.get(qn('w:val')) not in ('continuous', 'nextColumn')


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
        self.placeholders = set()  # Reserved places, removed before the pages are finished.
        self.unplaced = False  # Something was written outside the document.
        self.replaced = {}  # An old frame: what was first written in its place.
        self.leaving = frozenset()  # Lines of unused Word sections that go once the file is finished.
        self.headings = {original[p - 1] for p in headings}
        self.filled = {node for node in original if node not in self.headings and not _blank(node)}
        self.above = {section: {original[p - 1] for p in positions}
                      for section, positions in blank_above(original, section_by_pos).items()}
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
                                               split=len(boundaries) > 2, divider=divider,
                                               ordinary=not cover and not divider and any(
                                                   node in self.filled for node in nodes)))
                for node in nodes:
                    self.owner[node] = region
            start = end + 1
        # Section titles that start a page in this design, and full-page
        # dividers that nothing follows on their page.
        self.apart, self.divided = [], set()
        for position in sorted(headings):
            title, following = original[position - 1], original[position:]
            if self._beside(title, reversed(original[:position - 1]), -1) is None:
                self.apart.append((title, -1, None))
            if not _is_native_divider_background(title, _text(title)):
                continue
            self.divided.add(section_by_pos.get(position))
            if self._beside(title, following, 1) is None:
                # The section's own first content may be what starts the next page.
                opener = next((node for node in following if node not in self.headings and _sequence(node)), None)
                own = self.logical_owner.get(opener) == self.logical_owner[title]
                self.apart.append((title, 1, opener if own else None))

    def _beside(self, title, nodes, step):
        """What else prints on this title's page, looking back (-1) or ahead (1)."""
        if not next(iter(_sequence(title)[::-step]), True):
            return None
        for node in nodes:
            for prints in _sequence(node)[::step]:
                if not prints:
                    return None
                if node not in self.headings or self.logical_owner.get(node) != self.logical_owner.get(title):
                    return node
        return None

    def word_section(self, element):
        """The design's own Word section that this belongs to."""
        region = self.owner.get(element)
        return None if region is None else self.source_word_sections[region]

    def _root(self, element):
        while element is not None and element.getparent() is not self.body:
            element = element.getparent()
        return element

    def emitted(self, element, origin=None, *, kind='text'):
        root = self._root(element)
        source = self._root(origin) if origin is not None else root
        if root is None:
            self.unplaced = True
            return
        if root not in self.owner and source in self.owner:
            self.owner[root] = self.owner[source]
        if source in self.logical_owner:
            self.logical_owner[root] = self.logical_owner[source]
        if source in self.source_positions:
            self.replaced.setdefault(source, root)
        self.live.add(root)
        self.kinds[root] = kind

    def protected(self, element):
        """Whether this is on pages that keep the design's own empty lines."""
        region = self.owner.get(self._root(element))
        return region is not None and self.regions[region].protected

    def assigned(self, element, origin):
        root, source = self._root(element), self._root(origin)
        if root is not None and source in self.owner:
            self.owner[root] = self.owner[source]
            self.logical_owner[root] = self.logical_owner.get(source)

    def reaches(self, end, element):
        """Whether a section that got to ``end`` goes on to this next element of it.

        An empty line on the page of the following title, or on a page of its
        own, is not part of it.
        """
        return end is None or not _blank(element) or self.owner.get(element) == self.owner.get(end)

    def last_printed(self, section):
        """The last thing this section prints, kept or new."""
        return next((node for node in reversed(self.body)
                     if self.logical_owner.get(node) == section and not _blank(node)), None)

    def only_divider(self, section, end):
        """Whether this design's section is just a full-page divider."""
        region = self.owner.get(end)
        return (section in self.divided and region is not None and self.regions[region].divider
                and all(node in self.headings or (node not in self.filled and _blank(node)) for node in self.body
                        if self.logical_owner.get(node) == section and node not in self.placeholders))

    def follow(self, node, element):
        """Put this straight after a node, in the same Word section."""
        if _boundary(node) is not None:
            self.close_after(node)
        node.addnext(element)
        self.assigned(element, node)

    def open_page(self, section, end, element):
        """Put this on an ordinary page after its section's divider.

        On the divider's own page it would print over the artwork.
        """
        region = self.owner[end]
        nodes = [node for node in self.body if self.owner.get(node) == region]
        last = nodes[-1]
        # The design may already leave an empty page after this divider.
        opened = next((node for node in nodes if self.logical_owner.get(node) == section and turns_page(node)
                       and node not in self.headings and node not in self.placeholders), None)
        if (opened is not None or self.source_header_scope is not None or self.regions[region].split
                or self.logical_owner.get(last, section) != section):
            # A verified design keeps exactly its own Word sections, and pages
            # that share one stay in it. This starts a new page there once
            # everything is written.
            self.follow(end if opened is None else opened, element)
            return
        ordinary = [index for index, item in enumerate(self.regions) if item.ordinary]
        if ordinary:
            # The nearest pages that hold content; the later one when equal.
            nearest = min(ordinary, key=lambda index: (abs(index - region), index < region))
            properties = deepcopy(self.regions[nearest].properties)
        else:
            properties = deepcopy(self.regions[region].properties)
        for kind in list(properties.findall(qn('w:type'))):
            properties.remove(kind)
        for numbering in properties.findall(qn('w:pgNumType')):
            numbering.attrib.pop(qn('w:start'), None)  # Page numbers continue.
        self.regions.insert(region + 1, PageRegion(properties, deepcopy(properties), False, ordinary=True))
        self.source_word_sections.insert(region + 1, max(self.source_word_sections) + 1)
        for node, index in self.owner.items():
            if index > region:
                self.owner[node] = index + 1
        if last.tag == qn('w:sectPr'):
            # The divider ends the document: its settings now close its page.
            own = boundary_paragraph(deepcopy(last))
            last.addprevious(own)
            self.owner[own], self.logical_owner[own] = region, section
            for child in list(last):
                last.remove(child)
            last.extend(deepcopy(child) for child in properties)
            closing = last
        else:
            closing = boundary_paragraph(deepcopy(properties))
            last.addnext(closing)
        self.owner[closing], self.logical_owner[closing] = region + 1, section
        closing.addprevious(element)
        self.assigned(element, closing)

    def _keep_titles_apart(self):
        """Whatever was written around them, sections and dividers keep their own pages.

        A page break may have gone with the old content that carried it, or may
        now come after an earlier part.
        """
        for title, step, opener in self.apart:
            if title.getparent() is not self.body:
                continue
            beside = self._beside(title, title.itersiblings(preceding=step < 0), step)
            if beside is None:
                continue
            if step > 0 and beside.tag == qn('w:p') and beside in self.live:
                beside.get_or_add_pPr().get_or_add_pageBreakBefore().val = True
            else:
                start = page_start()
                (beside.addprevious if step > 0 else beside.addnext)(start)
                self.assigned(start, beside)
            # New content goes on under it. Kept content still starts its own page.
            moved = self.replaced.get(opener, opener)
            if moved is not None and moved is not beside and (moved in self.live or _blank(moved)):
                _drop_turns(moved)

    def drop_emptied_lines(self):
        """Old lines this build emptied leave no gap beside new content.

        They would push a picture that fills its page onto the next one, or be
        pushed there by it. Spacing the design itself left empty stays.
        """
        from app.monthly_report_native_layout import _discardable_picture_anchor
        kept = self.live | self.support | self.headings
        for node in [node for node in self.body if node in self.live]:
            for step in ("getprevious", "getnext"):
                line = getattr(node, step)()
                while line in self.filled and line not in kept and _discardable_picture_anchor(line):
                    following = getattr(line, step)()
                    if turns_page(line):
                        start = page_start()
                        line.addprevious(start)
                        self.assigned(start, line)
                        self.replaced.setdefault(line, start)
                        following = None
                    self.body.remove(line)
                    line = following

    def close_gaps(self, unused=None):
        """No empty page stays where this build took content out or put less in.

        Empty pages and lines the design itself has between unchanged content stay. The Word sections in
        ``unused`` go as a whole once this file is finished, so their neighbours follow each other already.
        """
        self._keep_titles_apart()  # What ended the page before one may have gone with a left-out section.
        if unused is not None and unused.applies(self):
            self.leaving = {node for node in self.body if self.word_section(node) in unused.source_sections}
        nodes = []  # The last thing that prints, and what follows it without printing.
        for node in list(self.body):
            if node in self.leaving:
                continue
            if node is self.body[-1] or not _blank(node):
                if nodes and not self._as_designed([*nodes, node]):
                    self._close_gap(*nodes, opening=node)
                nodes = [node]
            elif nodes:
                nodes.append(node)

    def _as_designed(self, nodes):
        """Whether these follow each other in the design too, with nothing emptied between them."""
        at = [len(self.source_positions) if node is self.body[-1] else self.source_positions.get(node, 0) for node in nodes]
        leaving = {self.source_positions.get(node) for node in self.leaving}
        return (at[0] > 0 and at == [place for place in range(at[0], at[-1] + 1) if place not in leaving]
                and not any(map(self._emptied, nodes[1:-1])))

    def _emptied(self, line):
        """Whether this blank line held something in the design, or is new."""
        return line not in self.source_positions or line in self.filled or line in self.headings

    def _close_gap(self, last, *lines, opening):
        """Let one page at most end between what the first and the last of these print."""
        nodes = [last, *lines, opening]
        breaks = _outer_turns(last, -1)[::-1] + [turn for node in nodes[1:] for turn in _outer_turns(node)]
        ends = [node for node in nodes[:-1] if _boundary(node) is not None and _begins_page(next(
            settings for item in node.itersiblings()
            if item not in self.leaving and (settings := _boundary(item)) is not None))]
        if opening is self.body[-1]:
            ends.append(opening)
        above = nodes.index(ends[-1]) if ends else 0  # So many of the lines stand above the last page end.
        if breaks and not ends:
            turn = breaks.pop()
            above = nodes.index(self._root(turn)) - (turn.tag == qn('w:pageBreakBefore'))
        for turn in breaks:  # The end of a Word section, or of the report, ends its page without one.
            turn.getparent().remove(turn)
        # The design's own blank lines still fit below content that did not change.
        fuller = last in self.live or last not in self.source_positions
        for line in lines[:above]:
            if line.tag == qn('w:p') and (fuller or self._emptied(line)):
                _flatten(line)

    def close_after(self, node):
        """Move a Word section break off this paragraph, so more can follow in its section."""
        closing = boundary_paragraph(_boundary(node))
        node.addnext(closing)
        self.assigned(closing, node)
        return closing

    def trailing_picture_space(self, document, origin):
        """Reserve retained empty paragraphs through their next page boundary.

        Source paragraphs are not removed, moved or reinterpreted as consent.
        This only budgets space for a new final document-page picture. Unknown
        markup stops the scan rather than claiming it is disposable scaffolding.
        """
        total = 0
        node = origin.getnext()
        allowed = {qn('w:p'), qn('w:pPr'), qn('w:r'), qn('w:rPr'), qn('w:t'), qn('w:br')}
        reserved = getattr(self, 'placeholders', ())  # Gone before the file is finished.
        while node is not None and node.tag == qn('w:p'):
            if node in reserved:
                node = node.getnext()
                continue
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
        self._reflow(document)
        self._keep_titles_apart()

    def _reflow(self, document):
        """Remove obsolete scaffolding only with positive replacement evidence."""
        from app.monthly_report_native_layout import _discardable_picture_anchor
        current_nodes = self.live | self.support | self.headings
        def empty(node):
            return node not in current_nodes and _discardable_picture_anchor(node)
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
            elif region.split and all(empty(node) and not turns_page(node) for node in nodes):
                continue  # Empty lines above the next title. They have no page of their own.
            elif (self.source_header_scope is None and not self.filled.isdisjoint(nodes)
                  and all(_blank(node) and node not in current_nodes for node in nodes)):
                changed = True
                continue  # Nothing took the place of its old content.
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
                following = output[index + 1][0]
                if following.split or _begins_page(following.original_properties):
                    # This section break now starts the page that follows.
                    while len(nodes) > 1 and empty(nodes[-1]):
                        self.body.remove(nodes.pop())
                    _drop_turns(nodes[-1], -1)
                paragraph = boundary_paragraph(properties)
                self.body.append(paragraph)
                self.owner[paragraph] = self.regions.index(region)
                # The reflow separator closes the preceding logical content.
                # Without this ownership a later report-only omission retains
                # the empty boundary and may print a blank section page.
                self.logical_owner[paragraph] = self.logical_owner.get(nodes[-1])
                self.reflow_boundaries[paragraph] = (self.regions.index(region), nodes[-1])
