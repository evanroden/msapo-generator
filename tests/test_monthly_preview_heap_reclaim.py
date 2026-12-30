"""Preview heap reclamation retains the existing guarded conversion policy."""
import ctypes
import gc
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import monthly_report_render_jobs as jobs

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


def _rss_mib():
    """Memory in use, after the clean-up that the app runs before a preview.

    The C library may keep freed memory for later. How much depends on the
    largest block freed before, so on the tests that ran earlier.
    """
    gc.collect()
    jobs._reclaim_preview_heap()
    with open("/proc/self/statm", encoding="ascii") as handle:
        pages = int(handle.read().split()[1])
    return pages * os.sysconf("SC_PAGE_SIZE") / (1024 * 1024)


@pytest.mark.skipif(os.name != "posix" or not Path("/proc/self/statm").exists(),
                    reason="Linux resident-set measurement")
def test_repeated_large_pdf_ingest_does_not_retain_native_store(monkeypatch, tmp_path):
    """PyMuPDF's process-wide store must not grow with every ingest.

    Run #286: one 48-page photographic PDF ingest retains ~45 MiB in the
    store; three ingests retain ~135 MiB and nothing ever releases it, so
    in a 512 MiB container the preview admission headroom is eaten until
    every preview is refused. Ingest releases the store when it finishes,
    so repeated ingests stay near the baseline.
    """
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from scripts.qa_large_source_pdf import _large_source_pdf
    from scripts.qa_monthly_preview_latency_e2e import _profile
    from app import monthly_report_sources as sources

    large = _large_source_pdf("heap-reclaim-large")
    block = bytearray(31 * 1024 * 1024)
    del block  # From now on the C library keeps up to 62 MiB.
    baseline = _rss_mib()
    for index in range(3):
        sources.ingest(_profile(f"heap-reclaim-{index}"),
                       "synthetic-preview-large.pdf", large)
    growth = _rss_mib() - baseline
    assert growth < 40, f"three ingests retained {growth:.1f} MiB of native store"


@pytest.mark.skipif(os.name != "posix", reason="POSIX conversion lease")
def test_reclaim_only_runs_inside_a_preview_conversion_lease(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(jobs, "_coordination_root", lambda: tmp_path)
    monkeypatch.setattr("app.office_process.require_idle", lambda wait_seconds=0: None)
    monkeypatch.setattr(jobs, "_reclaim_preview_heap", lambda: calls.append("preview"))
    try:
        jobs._WORK_LOCAL.active = True
        jobs._WORK_LOCAL.preview_guard = lambda: None
        with jobs.conversion_slot(wait_seconds=0):
            pass
        assert calls == ["preview"]

        jobs._WORK_LOCAL.active = False
        jobs._WORK_LOCAL.preview_guard = None
        with jobs.conversion_slot(wait_seconds=0):
            pass
        assert calls == ["preview"], "Foreground conversion must not gain a trim requirement."
    finally:
        jobs._WORK_LOCAL.active = False
        jobs._WORK_LOCAL.preview_guard = None


@pytest.mark.skipif(os.name != "posix", reason="glibc-specific allocator hint")
def test_reclaim_uses_allocator_hint_without_changing_guard(monkeypatch):
    calls = []

    class FakeTrim:
        def __call__(self, padding):
            calls.append(padding)
            return 1

    monkeypatch.setattr(ctypes, "CDLL", lambda name: SimpleNamespace(malloc_trim=FakeTrim()))
    jobs._reclaim_preview_heap()
    assert calls == [0]

    monkeypatch.setattr(ctypes, "CDLL", lambda name: SimpleNamespace())
    jobs._reclaim_preview_heap()  # Non-glibc POSIX platforms remain supported.

    # The memory guard is unmodified: insufficient reported headroom is refused.
    monkeypatch.setattr(jobs, "memory_headroom", lambda: jobs.PREVIEW_HEADROOM_BYTES - 1)
    jobs._WORK_LOCAL.active = True
    guard = jobs._PreviewMemoryGuard(jobs.PREVIEW_HEADROOM_BYTES)
    jobs._WORK_LOCAL.preview_guard = guard
    try:
        with pytest.raises(jobs.RenderBusy, match="Preview is queued"):
            guard()
    finally:
        jobs._WORK_LOCAL.active = False
        jobs._WORK_LOCAL.preview_guard = None
