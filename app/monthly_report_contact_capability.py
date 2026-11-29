"""Contact-field creation cannot promise geometry absent from a native design.

This is a necessary capability check, never renderer approval. Existing table,
source-view and layout checks remain authoritative at preview/output time.
"""
from contextlib import nullcontext

from docx.oxml.ns import qn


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
        # Match the native renderer's pool of possible source table prototypes.
        # A grid containing drawing artwork is not a plain table prototype.
        return any(node.tag == qn('w:tbl') and node.find(qn('w:tr')) is not None
                   and not any(True for _ in node.iter(qn('a:blip')))
                   for node in body)
