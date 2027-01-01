"""Output-only page policy for approved organization diagrams and contacts.

Inputs are exact current-report output nodes, never source guesses. This module
does not touch a library/default, re-encode pictures or rewrite contact data.
"""
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.monthly_report_picture_titles import PICTURE_LABELS
from app.monthly_report_table_pagination import keep_current_header_with_rows


_CHART_TITLES = {
    "organizational chart", "organization chart", "organization and reporting lines",
}


def label_current_diagram(root, key):
    """Add safe alt text after previous-client drawing metadata was removed.

    The pixels, reference and image-part identity are never changed. Descriptions
    cannot import unreviewed source contact information or an old client's title.
    """
    if root is None or (label := PICTURE_LABELS.get(key)) is None:
        return
    for kind in ("wp:docPr", "pic:cNvPr"):
        for node in root.iter(qn(kind)):
            node.set("descr", label)
            node.set("title", label)


def repeat_current_contact_headers(table):
    """Repeat a proven current contact table's heading, even if source-bound.

    Only the caller's exact current contact tables qualify. A zero-row or
    header-only table is not inflated with an invented person.
    """
    if (table is not None and table.tag == qn("w:tbl")
            and len(table.findall(qn("w:tr"))) > 1):
        keep_current_header_with_rows(table, keep_all_rows_intact=True)


def _plain_text(node):
    return "".join(item.text or "" for item in node.iter(qn("w:t"))).strip().casefold()


def _is_page_boundary(node):
    if node.tag == qn("w:sectPr") or any(True for _ in node.iter(qn("w:sectPr"))):
        return True
    if any(br.get(qn("w:type")) == "page" for br in node.iter(qn("w:br"))):
        return True
    return any(flag.get(qn("w:val"), "1").casefold() not in {"0", "false", "off"}
               for flag in node.iter(qn("w:pageBreakBefore")))


def _ensure_page_start(body, root, *, title_words=(), force=False):
    if root is None or root.getparent() is not body:
        return
    anchor = root
    previous = root.getprevious()
    if (previous is not None and previous.tag == qn("w:p")
            and _plain_text(previous) in title_words):
        anchor = previous  # Move a recognized title with its diagram.
    if _is_page_boundary(anchor):
        return
    previous = anchor.getprevious()
    while previous is not None and not force:
        # Native section breaks and existing authored page breaks already
        # give the chart its own page; do not create a blank intermediate page.
        if _is_page_boundary(previous):
            return
        if (previous.tag == qn("w:tbl") or _plain_text(previous)
                or any(previous.iter(qn("a:blip")))):
            break
        previous = previous.getprevious()
    if previous is None and not force:
        return
    if anchor.tag == qn("w:p"):
        properties = anchor.get_or_add_pPr()
        flag = properties.find(qn("w:pageBreakBefore"))
        if flag is None:
            flag = OxmlElement("w:pageBreakBefore")
            properties.append(flag)
        flag.attrib.pop(qn("w:val"), None)
    else:
        # A diagram inside a table cannot carry paragraph pageBreakBefore.
        # The new separator is part of the output copy only, not its original.
        paragraph, properties = OxmlElement("w:p"), OxmlElement("w:pPr")
        properties.append(OxmlElement("w:pageBreakBefore"))
        paragraph.append(properties)
        anchor.addprevious(paragraph)


_WORKFLOW_TITLES = (
    "business hours workflow", "business-hours workflow",
    "after hours workflow", "after-hours workflow",
    "business-hours outage procedure", "business hours outage procedure",
    "after-hours outage procedure", "after hours outage procedure",
    "daytime outage procedure", "workflow diagram", "outage workflow",
)


def separate_current_diagrams(body, chart_roots, workflow_roots):
    """Start charts and each following workflow cleanly, without rearranging.

    The hand-made reports give each outage workflow its own page (#1780
    item 7), so a workflow that follows another diagram starts a new page
    unless a source page boundary already separates them. The first
    diagram may still share its section heading page.
    """
    nodes = list(body)
    charts = [node for node in dict.fromkeys(chart_roots) if node.getparent() is body]
    workflows = [node for node in dict.fromkeys(workflow_roots) if node.getparent() is body]
    if charts:
        _ensure_page_start(body, min(charts, key=nodes.index), title_words=_CHART_TITLES)
    order = {node: index for index, node in enumerate(body)}
    diagrams = sorted((*charts, *workflows), key=order.__getitem__)
    for workflow in sorted(workflows, key=order.__getitem__):
        order = {node: index for index, node in enumerate(body)}
        earlier = [node for node in diagrams if order[node] < order[workflow]]
        if not earlier:
            continue
        previous = earlier[-1]
        # Only a boundary after the preceding diagram separates the two:
        # its own pageBreakBefore starts its page, it does not end it.
        # A section closing on that diagram does end its page.
        anchor = workflow
        title = workflow.getprevious()
        if (title is not None and title.tag == qn("w:p")
                and _plain_text(title) in _WORKFLOW_TITLES):
            anchor = title
        between = list(body)[order[previous] + 1:order[anchor]]
        separated = (previous.find(".//" + qn("w:sectPr")) is not None
                     or any(_is_page_boundary(node) for node in between))
        if not separated:
            _ensure_page_start(body, workflow, title_words=_WORKFLOW_TITLES, force=True)
