"""Prepare asset-manager workflow screenshots or PDF pages, without authoring content."""
from pathlib import Path

from app.monthly_report_picture_uploader import PICTURE_SUFFIXES

WORKFLOW_KEYS = frozenset(('business_hours_workflow', 'after_hours_workflow'))
MAX_PARTS = 8
MAX_BYTES = 20 * 1024 * 1024


def upload_workflow_parts(uploads, *, contract, key):
    """All or nothing: ordered uploads become assets for the existing review."""
    import pymupdf
    from app.monthly_report_docx import normalize_report_image
    from app.monthly_report_financial_policy import financial_output_gate
    from app.monthly_report_print_pages import print_page_image
    from app.monthly_report_sources import _visually_blank_pdf_raster
    from app.ocr import _MAX_PIXELS_PER_FRAME

    if not uploads or len(uploads) > MAX_PARTS or sum(upload.size for upload in uploads) > MAX_BYTES:
        raise ValueError('Choose up to eight workflow pictures or PDF pages, totaling at most 20 MB.')
    result = []
    for upload in uploads:
        suffix = Path(upload.name).suffix.lower()
        data = upload.getvalue()
        if len(data) != upload.size:
            raise ValueError('The workflow upload changed while it was being read. Choose the files again.')
        if suffix in PICTURE_SUFFIXES:
            result.append(normalize_report_image(data, suffix, contract=contract, key=key, line_art=True))
        elif suffix == '.pdf':
            try:
                with pymupdf.open(stream=data, filetype='pdf') as pdf:
                    if not pdf.is_pdf or pdf.needs_pass or not 1 <= len(pdf) <= MAX_PARTS - len(result):
                        raise ValueError('Use an unlocked PDF with up to eight pages total across these files.')
                    for page in pdf:
                        decision = financial_output_gate(text=page.get_text())
                        if not decision.allowed:
                            raise ValueError(decision.reason)
                        image = print_page_image(page, max_pixels=_MAX_PIXELS_PER_FRAME)
                        if _visually_blank_pdf_raster(image):
                            raise ValueError('Remove blank pages from the workflow PDF before adding it.')
                        result.append(image)
            except (pymupdf.FileDataError, RuntimeError) as exc:
                raise ValueError('This workflow PDF could not be read. Try exporting it again or upload screenshots.') from exc
        else:
            raise ValueError('Choose workflow screenshots (PNG, JPG, HEIC or WebP) or PDFs.')
        if len(result) > MAX_PARTS:
            raise ValueError('Choose up to eight workflow pictures or PDF pages at a time.')
    if sum(len(image.data) for image in result) > MAX_BYTES:
        raise ValueError('The printable workflow pages exceed 20 MB. Use fewer or smaller pages.')
    return tuple(result)


def replace_uploaded_workflow(block, uploads, assets, *, profile):
    from app.monthly_report_asset_instances import new_asset_instance, with_asset_instances
    from app.monthly_report_library import asset_reference
    from app.monthly_report_model import ResolvedBlock

    if block.key not in WORKFLOW_KEYS:
        raise ValueError('Choose a workflow slot before adding workflow artwork.')
    prepared = upload_workflow_parts(uploads, contract=profile.contract, key=profile.key)
    pairs = tuple((asset_reference(image.data, image.extension), image.data) for image in prepared)
    updated = with_asset_instances(
        ResolvedBlock(block.key, 'Replace once', asset_hashes=tuple(ref for ref, _ in pairs)),
        tuple(new_asset_instance(ref) for ref, _ in pairs),
    )
    assets.update(pairs)
    return updated
