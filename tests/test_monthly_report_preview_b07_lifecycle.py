"""Synthetic #491: warmed stale completion, failed replacement, scoped retry.

Control only worker delivery; real ticket storage and raster reads must remain
owner-scoped. No timing threshold, sleep, hosting or cache policy change.
"""
from concurrent.futures import Future
from threading import BoundedSemaphore
from unittest.mock import patch

import pymupdf as fitz

from app import monthly_report_section_preview_ui as ui
from app import monthly_report_preview_store as preview_store
from app.monthly_report_preview import ReportPreview


def _pdf(marker):
    with fitz.open() as doc:
        for index in range(2):
            page = doc.new_page(width=612, height=792)
            page.insert_text((72, 72), f"SYNTHETIC {marker} {index + 1}")
        return ReportPreview(doc.tobytes(), 2, marker, "September 2026")


def test_warmed_superseded_ticket_and_failed_replacement_retry(monkeypatch):
    jobs = []

    class Worker:
        def submit(self, fn, *args):
            future = Future()
            jobs.append(future)
            return future

    store = preview_store.PreviewStore()
    slot = BoundedSemaphore(1)
    monkeypatch.setattr(ui, "STORE", store)
    monkeypatch.setattr(ui, "_PREVIEW_WORKER", Worker())
    monkeypatch.setattr(ui, "_PREVIEW_SLOT", slot)
    old = ("revision-a", {"edit": "Old synthetic note"}, {}, "Activity")
    latest = ("revision-b", {"edit": "New synthetic note"}, {}, "Activity")
    state = {
        "owner": "synthetic-b07",
        "report_identity": ("contract", "site", "month"),
        "wanted": {"activity": old[0]},
        "queue": {"activity": old},
        "requests": {"activity": old},
        "generations": {"activity": 1},
        "cache": {}, "last_good": {}, "running": None,
        "visible": {"activity": True}, "page_requests": {}, "ready_after": {},
    }
    monkeypatch.setattr(ui, "_ordered_preview_state", lambda prefix: state)
    try:
        ui._advance_preview_queue(state)
        assert len(jobs) == 1

        # The old worker has created and warmed a real ticket, but its
        # completion has not yet been delivered to the editor.
        stale = store.put(state["owner"], _pdf("OLD"))
        cold = store.pages(state["owner"], stale, (0, 1))
        assert len(cold) == 2
        with patch.object(preview_store.fitz, "open", wraps=preview_store.fitz.open) as opener:
            assert store.pages(state["owner"], stale, (0, 1)) == cold
            assert opener.call_count == 0

        state["wanted"]["activity"] = latest[0]
        state["generations"]["activity"] = 2
        state["requests"]["activity"] = latest
        state["queue"]["activity"] = latest
        jobs[0].set_result({"ticket": stale, "pages": 2})
        slot.release()
        ui._advance_preview_queue(state)
        assert len(jobs) == 2
        assert state["running_request"][1] is latest[1]
        assert ui._current_entry(state, "activity") is None
        assert store.pages(state["owner"], stale, (0, 1)) is None
        assert store.stats()["raster_entries"] == 0

        jobs[1].set_exception(RuntimeError("Synthetic converter failure"))
        slot.release()
        ui._advance_preview_queue(state)
        failed = ui._current_entry(state, "activity")
        assert failed["fingerprint"] == latest[0]
        assert "edits are still here" in failed["error"]
        assert state["requests"]["activity"] is latest
        assert state["running"] is None

        ui._retry_preview("synthetic", "activity")
        ui._advance_preview_queue(state)
        assert len(jobs) == 3
        assert state["running_request"][1] is latest[1]
        assert ui._current_entry(state, "activity") is None
        fresh = store.put(state["owner"], _pdf("NEW"))
        jobs[2].set_result({"ticket": fresh, "pages": 2})
        slot.release()
        ui._advance_preview_queue(state)
        assert ui._current_entry(state, "activity")["ticket"] == fresh
        assert state["requests"]["activity"][1]["edit"] == "New synthetic note"
        with patch.object(preview_store.fitz, "open", wraps=preview_store.fitz.open) as opener:
            new_cold = store.pages(state["owner"], fresh, (0, 1))
            assert opener.call_count == 1
            opener.reset_mock()
            assert store.pages(state["owner"], fresh, (0, 1)) == new_cold
            assert opener.call_count == 0
        assert all(a[0] == b[0] and a[1] != b[1] for a, b in zip(cold, new_cold, strict=True))
        assert store.pages("other-owner", fresh, (0, 1)) is None
        assert not state["queue"] and state["running"] is None
        assert slot.acquire(False)
        slot.release()
        store.discard(state["owner"], fresh)
        assert store.stats() == {"pdf_bytes": 0, "raster_bytes": 0,
                                 "pdf_entries": 0, "raster_entries": 0}
    finally:
        store.close()
