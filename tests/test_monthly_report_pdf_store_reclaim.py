"""PDF cache cleanup returns unused allocator pages without changing the PDF."""
from pathlib import Path
import subprocess
import sys
import textwrap


def test_pdf_store_cleanup_reclaims_unused_heap_from_fragmented_process():
    script = textwrap.dedent('''
        import ctypes
        import gc
        import os
        import sys
        import pymupdf
        from app.monthly_report_render_jobs import release_pdf_store

        # Non-glibc platforms still exercise the supported best-effort path.
        libc = ctypes.CDLL(None)
        trim = getattr(libc, "malloc_trim", None) if sys.platform.startswith("linux") else None
        if trim is None or not os.path.exists("/proc/self/statm"):
            assert release_pdf_store() is None
            raise SystemExit(0)

        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((40, 40), "Synthetic inspection")
            raw = document.tobytes()
            assert page.get_pixmap().width > 0

        # Retain a quarter of small blocks so freed pages are interspersed
        # through the allocator, like a long-lived report-editing process.
        blocks = [bytearray(b"x" * (8192 + (i % 11) * 1024)) for i in range(8000)]
        blocks[:] = [value if i % 4 == 0 else None for i, value in enumerate(blocks)]
        gc.collect()

        def rss():
            with open("/proc/self/statm", encoding="ascii") as stream:
                return int(stream.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")

        before = rss()
        release_pdf_store()
        after = rss()
        assert before - after >= 24 * 1024 * 1024, (before, after)
        assert blocks[0][0] == ord("x") and blocks[4][0] == ord("x")
        with pymupdf.open(stream=raw, filetype="pdf") as reopened:
            assert "Synthetic inspection" in reopened[0].get_text()
    ''')
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_pdf_store_cleanup_remains_best_effort_without_allocator_hint(monkeypatch):
    import ctypes
    from types import SimpleNamespace

    from app.monthly_report_render_jobs import release_pdf_store

    monkeypatch.setattr(ctypes, "CDLL", lambda _name: SimpleNamespace())
    assert release_pdf_store() is None


def test_pdf_store_cleanup_remains_best_effort_if_cache_release_fails(monkeypatch):
    import pymupdf

    from app.monthly_report_render_jobs import release_pdf_store

    def unavailable(_percent):
        raise OSError("Synthetic cache failure")

    monkeypatch.setattr(pymupdf.TOOLS, "store_shrink", unavailable)
    assert release_pdf_store() is None
