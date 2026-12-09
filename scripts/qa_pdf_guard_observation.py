"""Synthetic CI-only observations; preserve every PDF admission decision."""
import pytest


@pytest.fixture(autouse=True)
def observe_pdf_guard(monkeypatch):
    from app import monthly_report_docx as renderer
    from app import monthly_report_render_jobs as jobs

    original_headroom = jobs.memory_headroom
    original_required = renderer._pdf_conversion_headroom

    def headroom():
        result = original_headroom()
        print('PDF_GUARD_HEADROOM', repr(result), 'status', repr(jobs._memory_status()), flush=True)
        return result

    def required(*args):
        result = original_required(*args)
        print('PDF_GUARD_REQUIRED', repr(args), result, flush=True)
        return result

    monkeypatch.setattr(jobs, 'memory_headroom', headroom)
    monkeypatch.setattr(renderer, '_pdf_conversion_headroom', required)
