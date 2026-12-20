"""Native space owned by exact old Capital prose excluded during intake."""
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph


def omission_prefix(source_digest, period):
    return f"capital-rollover-omit:v1:{source_digest}:{period.key}:"


def omission_references(inspection, plans, profile, period):
    if profile is None or period is None:
        return ()
    from app.monthly_report_start_import import analyze_starting_report

    selected = {identity for plan in plans for identity in plan.get("selected", ())}
    for plan in plans:
        omitted = plan.get("prior_capital_notes", ())
        month = plan.get("prior_capital_source_period")
        if (plan.get("key") != "capital" or not plan.get("automatic") or not omitted or not month
                or plan.get("source_sha256") != inspection.sha256):
            continue
        analysis = analyze_starting_report(inspection, profile, period, confirmed_period=tuple(month))
        if analysis.site_relation not in ("same", "subset"):
            return ()
        proved = set(analysis.prior_capital_notes) - selected
        return tuple(omission_prefix(inspection.sha256, period) + identity
                     for identity in dict.fromkeys(omitted) if identity in proved)
    return ()


def disposable_paragraph(element, document):
    """Plain presentational prose only; do not even clear spacing on proof failure."""
    if element.tag != qn("w:p"):
        return False
    props = {qn("w:" + name) for name in ("pStyle", "spacing", "ind", "jc", "widowControl")}
    for child in element:
        if child.tag == qn("w:pPr"):
            if any(prop.tag not in props or len(prop) for prop in child):
                return False
        elif child.tag != qn("w:r") or any(item.tag not in {qn("w:t"), qn("w:rPr")} for item in child):
            return False  # bookmarks, fields, notes, drawings, explicit breaks and links
    visible = {qn("w:drawing"), qn("w:pict"), qn("w:object")}
    if any(any(node.tag in visible for node in sibling.iter())
           for sibling in (element.getprevious(), element.getnext()) if sibling is not None):
        return False  # preserve a possible adjoining artwork caption
    paragraph = Paragraph(element, document._body)
    style = paragraph.style
    if style is None or style.style_id != "Normal" or style.base_style is not None:
        return False  # specialized caption/heading/anchoring or custom style inheritance
    from app.monthly_report_native_notes import plain_visible
    if not plain_visible(element, document.styles.element):
        return False
    defaults = document.styles.element.findall("./" + qn("w:docDefaults") + "/" + qn("w:pPrDefault")
                                            + "/" + qn("w:pPr"))
    return all(prop.tag in props and not len(prop)
               for style_props in (*style.element.findall(qn("w:pPr")), *defaults)
               for prop in style_props)
