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
