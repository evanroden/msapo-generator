"""Real guided Review with a controlled, synthetic preview renderer."""
import os
from pathlib import Path
import runpy
import sys
import time

root = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(root))
base = Path(os.environ.get("EPC_DATA_DIR", "")).resolve()
if (os.environ.get("EPC_MONTHLY_DOM_FIXTURE") != "1"
        or (base / "monthly-dom-synthetic-only.marker").read_text() != "synthetic-monthly-dom-v1"):
    raise RuntimeError("A disposable synthetic fixture is required.")

from app import monthly_report_review_preview_ui as review

if not getattr(review.preview_report, "_synthetic_held", False):
    def held(draft, loader, *, ticket_only=False):
        from app.device_identity import device_token
        from app.monthly_report_preview import ReportPreview
        from app.monthly_report_source_view_runtime import preview_fingerprint
        import pymupdf
        import streamlit as st
        assert ticket_only
        token = device_token(st.context.cookies)
        if not token:
            raise ValueError("A synthetic browser cookie is required")
        (base / ("preview-started-" + token)).touch()
        deadline = time.monotonic() + 60
        while not (base / ("preview-release-" + token)).exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("Synthetic preview hold expired")
            time.sleep(.05)
        with pymupdf.open() as document:
            for index in range(4):
                page = document.new_page(width=612, height=792)
                page.insert_text((72, 72), f"Synthetic draft preview page {index + 1}")
            return ReportPreview(document.tobytes(), len(document), preview_fingerprint(draft), draft.period.label)

    held._synthetic_held = True
    review.preview_report = held

runpy.run_path(str(root / "tests/fixtures/workspaces/monthly_app.py"), run_name="__main__")
