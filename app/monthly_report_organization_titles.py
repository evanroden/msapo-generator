"""Derivative organization titles follow included report content, never source facts."""
import re

from docx.oxml.ns import qn


def organization_title(draft):
    section = next((section for section in draft.sections
                    if section.key == 'organization' and section.included), None)
    if section is None or section.title != 'Organizational Chart':
        return None
    included = {spec.key for spec in section.blocks}
    blocks = {block.key: block for block in draft.blocks}

    def present(key):
        block = blocks.get(key)
        return bool(key in included and block and block.source != 'Omit' and (
            block.text.strip() or block.org_nodes or block.rows or block.asset_hashes
            or any(table.rows for table in block.extra_tables)))

    chart, contacts = present('org_chart'), present('contact_matrix')
    workflows = any(present(key) for key in ('business_hours_workflow', 'after_hours_workflow'))
    if workflows:
        return 'Organization and outage procedures' if chart or contacts else 'Outage procedures'
    if contacts and not chart:
        return 'Organization contacts'
    if contacts and chart:
        chart_block = blocks['org_chart']
        if not (chart_block.asset_hashes or chart_block.org_nodes):
            return 'Organization and contacts'
    return None


_DEFAULT_HEADING = re.compile(
    r'^(?P<prefix>(?:Section\s+)?(?:\d+[.:]?\s*)?)(?P<title>Organizational Chart)$',
    re.IGNORECASE,
)


def retitle_native_organization(document, draft, original, positions, section_by_pos, included):
    """Replace only plain, recognized default headings in the output body.

    Keep numbering, case, run properties and all non-text XML untouched. Never
    descend into artwork, fields, hyperlinks, table cells or custom headings.
    """
    title = organization_title(draft)
    if not title or 'organization' not in included:
        return ()
    from app.monthly_report_semantic_headings import _plain_heading_text
    changed = []
    for position in sorted(positions):
        if (type(position) is not int or not 1 <= position <= len(original)
                or section_by_pos.get(position) != 'organization'):
            continue
        paragraph = original[position - 1]
        if paragraph.getparent() is not document.element.body:
            continue
        text = _plain_heading_text(paragraph)
        match = _DEFAULT_HEADING.fullmatch(text)
        if match is None:
            continue
        replacement = title.upper() if match['title'].isupper() else title
        # Work against the exact run text, not its stripped inspection form.
        nodes = list(paragraph.iter(qn('w:t')))
        exact = ''.join(node.text or '' for node in nodes)
        start = exact.find(text) + match.start('title')
        end = start + len(match['title'])
        offset = 0
        emitted = False
        for node in nodes:
            value = node.text or ''
            left, right = max(0, start - offset), min(len(value), end - offset)
            if left < right:
                node.text = value[:left] + (replacement if not emitted else '') + value[right:]
                node.set(qn('xml:space'), 'preserve')
                emitted = True
            offset += len(value)
        changed.append(position)
    return tuple(changed)


def remove_excluded_organization_heading(document, draft, original, positions, section_by_pos):
    """Drop only plain, recognized default headings for an excluded organization section.

    When no organization section is included in the draft, the source's
    default "Organizational Chart" heading describes content that is not in
    the report, so the heading paragraph itself is removed. Contact pictures
    and other source content in the region are untouched. An included-but-
    empty organization section keeps its default heading: this keys on
    section inclusion state, never on emptiness, and never on the heading
    being unaccompanied.
    """
    if any(section.key == 'organization' and section.included for section in draft.sections):
        return ()
    from app.monthly_report_semantic_headings import _plain_heading_text
    removed = []
    for position in sorted(positions):
        if (type(position) is not int or not 1 <= position <= len(original)
                or section_by_pos.get(position) != 'organization'):
            continue
        paragraph = original[position - 1]
        if paragraph.getparent() is not document.element.body:
            continue
        if _DEFAULT_HEADING.fullmatch(_plain_heading_text(paragraph)) is None:
            continue
        paragraph.getparent().remove(paragraph)
        removed.append(position)
    return tuple(removed)


def remove_orphaned_leading_separator(document, pages, original, removed):
    """Remove a renderer-created first-page break only with exact proof.

    An excluded plain organization heading can be the sole output of an
    artificial reflow region. Its generated separator then creates a blank
    first page. Keep source section boundaries and any ambiguous chrome,
    numbering, cover content or page geometry untouched.
    """
    if not removed or not pages.fresh or pages.source_header_scope is not None:
        return False
    if document.element.find(qn('w:background')) is not None or not _plain_default_paragraph(document):
        return False
    body = document.element.body
    if len(body) < 3:
        return False
    separator = body[0]
    info = pages.reflow_boundaries.get(separator)
    if info is None or separator in pages.live or separator in pages.support or separator in pages.headings:
        return False
    region, origin = info
    if (origin not in {original[position - 1] for position in removed}
            or pages.logical_owner.get(separator) != 'organization'
            or not pages.regions[region].split or pages.regions[region].protected):
        return False

    # Accept only the exact inert paragraph created by NativePages.finish.
    if separator.tag != qn('w:p') or separator.attrib or len(separator) != 1:
        return False
    ppr = separator[0]
    if ppr.tag != qn('w:pPr') or ppr.attrib or len(ppr) != 2:
        return False
    spacing, prior = ppr
    expected_spacing = {qn('w:' + key): value for key, value in
                        {'before': '0', 'after': '0', 'line': '20', 'lineRule': 'exact'}.items()}
    if (spacing.tag != qn('w:spacing') or dict(spacing.attrib) != expected_spacing
            or len(spacing) or (spacing.text or '').strip() or prior.tag != qn('w:sectPr')):
        return False
    following = separator.getnext()
    next_region = pages.owner.get(following)
    if (following is None or following.tag == qn('w:sectPr') or next_region is None
            or pages.source_word_sections[region] != pages.source_word_sections[next_region]):
        return False
    from itertools import chain
    next_properties = None
    for node in chain((following,), following.itersiblings()):
        boundary = (node if node.tag == qn('w:sectPr') else
                    node.find('./' + qn('w:pPr') + '/' + qn('w:sectPr')))
        if boundary is None and node.find('.//' + qn('w:sectPr')) is not None:
            return False
        if boundary is not None:
            next_properties = boundary
            break
    if next_properties is None:
        return False

    # Refuse any header/footer, page numbering, first-page setting, border or
    # unfamiliar section property. Even equal-looking settings can affect a
    # physical first page. Equal geometry alone does not authorize removing it.
    safe = {qn('w:' + name) for name in ('pgSz', 'pgMar', 'cols', 'docGrid')}
    if any(child.tag not in safe for properties in (prior, next_properties) for child in properties):
        return False
    from lxml import etree
    if etree.tostring(prior, method='c14n', exclusive=True) != etree.tostring(next_properties, method='c14n', exclusive=True):
        return False
    body.remove(separator)
    return True


def _plain_default_paragraph(document):
    """Refuse possible ink or hidden layout inherited by the separator."""
    styles = document.styles.element
    safe = {qn('w:' + name) for name in (
        'spacing', 'ind', 'jc', 'keepNext', 'keepLines', 'widowControl',
        'contextualSpacing',
    )}

    def plain(properties):
        return properties is None or (not properties.attrib
                                      and all(child.tag in safe and not len(child)
                                              and not (child.text or '').strip()
                                              for child in properties))

    defaults = styles.findall('./' + qn('w:docDefaults') + '/' + qn('w:pPrDefault'))
    if (len(defaults) > 1 or (defaults and
            (len(defaults[0]) > 1 or any(child.tag != qn('w:pPr') for child in defaults[0])
             or not plain(defaults[0].find(qn('w:pPr')))))):
        return False
    definitions = styles.findall(qn('w:style'))
    by_id = {style.get(qn('w:styleId')): style for style in definitions
             if style.get(qn('w:styleId'))}
    if len(by_id) != sum(bool(style.get(qn('w:styleId'))) for style in definitions):
        return False
    default = [style for style in definitions
               if style.get(qn('w:type')) == 'paragraph'
               and style.get(qn('w:default'), '').lower() in ('1', 'true', 'on')]
    if len(default) != 1:
        return False
    style, seen = default[0], set()
    while style is not None:
        identifier = style.get(qn('w:styleId'))
        if (not identifier or identifier in seen or style.get(qn('w:type')) != 'paragraph'
                or len(style.findall(qn('w:pPr'))) > 1 or len(style.findall(qn('w:basedOn'))) > 1
                or not plain(style.find(qn('w:pPr')))):
            return False
        seen.add(identifier)
        parent = style.find(qn('w:basedOn'))
        if parent is None:
            return True
        style = by_id.get(parent.get(qn('w:val')))
        if style is None:
            return False
    return False
