"""Contact-field creation needs a verifiable design the renderer can place.

Owner decision (2026-12-11, #1174): contacts converted from a picture-only
source receive a standard native table layout automatically, so conversion
no longer requires pre-existing source table geometry. It still requires a
verifiable design with an Organization section to anchor that layout in.
This is a necessary capability check, never renderer approval. Existing
table, source-view and layout checks remain authoritative at output time.
"""
import re
from contextlib import nullcontext

from docx.oxml.ns import qn


def _compact(text):
    return re.sub(r"[^a-z0-9]", "", text.casefold())


def _has_organization_section(body, draft):
    titles = {_compact(section.title) for section in draft.sections
              if section.key == "organization"}
    titles |= {"organizationalchart", "organizationchart"}
    for node in body.iter(qn("w:p")):
        text = _compact("".join(t.text or "" for t in node.iter(qn("w:t"))))
        if text and any(text == title or text.startswith(title) for title in titles):
            return True
    return False


def can_create_contact_fields(draft):
    from app.monthly_report_designs import is_master, render_source_for
    from app.monthly_report_import import _package
    from app.monthly_report_operational_source import rendition_file
    from app.monthly_report_source_view_runtime import render_operation
    from app.monthly_report_xml_parser import parse_xml_stream

    with render_operation(draft) as operation:
        if operation.original is None:
            return True  # Built-in design supplies its own editable table.
        source = (rendition_file(operation.view) if operation.view is not None
                  else nullcontext(render_source_for(draft.profile) if is_master(draft.profile)
                                   else operation.original))
        with source as path:
            with _package(path) as archive:
                if 'word/document.xml' not in archive.namelist():
                    raise ValueError('The saved report design has no Word document part.')
                with archive.open('word/document.xml') as member:
                    root = parse_xml_stream(member).getroot()
        body = root.find(qn('w:body'))
        if body is None:
            raise ValueError('The saved report design has no document body.')
        # A plain source table lends its geometry; otherwise the renderer
        # supplies the standard contact layout (#1174), which still needs
        # the Organization section it is anchored in.
        if any(node.tag == qn('w:tbl') and node.find(qn('w:tr')) is not None
               and not any(True for _ in node.iter(qn('a:blip')))
               for node in body):
            return True
        return _has_organization_section(body, draft)
