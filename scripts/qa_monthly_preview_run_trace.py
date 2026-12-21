"""Start the marked localhost-only Monthly test fixture with bounded run receipts."""
from __future__ import annotations

from contextvars import ContextVar
from functools import wraps
from importlib.metadata import version
import json
import os
import sys
from threading import Lock
from time import monotonic, monotonic_ns
from weakref import WeakKeyDictionary, WeakValueDictionary

EVENTS = frozenset({"SCRIPT_STARTED", "SCRIPT_STOPPED_FOR_RERUN", "SCRIPT_STOPPED_WITH_SUCCESS",
                    "SCRIPT_STOPPED_WITH_COMPILE_ERROR", "FRAGMENT_STOPPED_WITH_SUCCESS", "SHUTDOWN"})


MAX_SESSIONS = 12
CONTROL_BUDGET = 160
ACTIVITY_BUDGET = 420


class SampleTrace:
    """Independent control and worker budgets for a single fresh browser session."""

    def __init__(self, number):
        self.number = number
        self.lock = Lock()
        self.sequence = self.control = self.activity = 0
        self.last_state = None

    def emit(self, stage, event, **extra):
        try:
            with self.lock:
                if stage == "activity":
                    if self.activity >= ACTIVITY_BUDGET:
                        return
                    self.activity += 1
                else:
                    if self.control >= CONTROL_BUDGET:
                        return
                    self.control += 1
                self.sequence += 1
                receipt = {"seq": self.sequence, "monotonic_ns": monotonic_ns(),
                           "session_number": self.number, "stage": stage, "event": event, **extra}
                print("MSAPO_PREVIEW_RUN " + json.dumps(receipt, separators=(",", ":")), flush=True)
        except (OSError, ValueError, TypeError):
            pass  # Diagnostics cannot change a script event or gate result.


def install(session_class):
    owners = WeakKeyDictionary()
    session_ids = WeakValueDictionary()
    lock = Lock()
    session_sequence = 0

    def emit(session, stage, event, **extra):
        nonlocal session_sequence
        with lock:
            trace = owners.get(session)
            if trace is None:
                if session_sequence >= MAX_SESSIONS:
                    return
                session_sequence += 1
                trace = owners[session] = SampleTrace(session_sequence)
                if isinstance(getattr(session, "id", None), str):
                    session_ids[session.id] = trace
        trace.emit(stage, event, **extra)

    def by_session_id(session_id):
        with lock:
            return session_ids.get(session_id)

    def watch(original, stage):
        @wraps(original)
        def observed(session, sender, event, *args, **kwargs):
            if event.name in EVENTS:
                extra = {}
                if event.name == "SCRIPT_STARTED":
                    fragments = kwargs.get("fragment_ids_this_run", args[4] if len(args) > 4 else None)
                    extra["run"] = "fragment" if fragments else "full"
                if stage == "event_loop":
                    extra["current_runner"] = sender is session._scriptrunner
                emit(session, stage, event.name, **extra)
            return original(session, sender, event, *args, **kwargs)
        return observed

    request = session_class._handle_rerun_script_request

    @wraps(request)
    def observe_request(session, state=None):
        # Never serialize messages, keys, fragment IDs, session IDs or exceptions.
        # Recognize only one fixed native-action suffix on an actual button trigger.
        done = state is not None and any(w.trigger_value and w.id.endswith("_source_manager_True")
                                         for w in state.widget_states.widgets)
        emit(session, "client", "RERUN_REQUEST", done_button=done,
             run="fragment" if state is not None and state.fragment_id else "full",
             auto=bool(state is not None and state.is_auto_rerun))
        return request(session, state)

    session_class._handle_rerun_script_request = observe_request
    session_class._on_scriptrunner_event = watch(session_class._on_scriptrunner_event, "runner")
    session_class._handle_scriptrunner_event_on_event_loop = watch(
        session_class._handle_scriptrunner_event_on_event_loop, "event_loop")
    return by_session_id


def install_activity(by_session_id):
    """Observe the real Activity scheduler and worker without feeding decisions back."""
    from os.path import basename
    from streamlit.runtime.scriptrunner import get_script_run_ctx
    from app import monthly_report_section_preview_ui as ui, monthly_report_render_jobs as render
    from app.monthly_report_visible_queue import QueueBusy
    from app.office_conversion_admission import OfficeLaneBusy
    from app.office_process import OfficeCleanupPending

    selected = ContextVar("qa_activity_sample", default=None)
    in_worker = ContextVar("qa_activity_worker", default=None)
    original_advance = ui._advance_preview_queue

    @wraps(original_advance)
    def advance(state):
        ctx = get_script_run_ctx(suppress_warning=True)
        trace = by_session_id(ctx.session_id) if ctx else None
        if trace is None or "activity" not in state["wanted"]:
            return original_advance(state)
        generation = state.get("generations", {}).get("activity", 0)
        token = selected.set((trace, generation))
        try:
            return original_advance(state)
        finally:
            selected.reset(token)
            entry = state["cache"].get("activity") or {}
            job = state.get("running")
            active = bool(job and job[0] == "activity")
            # Track state transitions, not every repeat of the same poll.
            status = (generation, bool(state.get("visible", {}).get("activity")),
                      "activity" in state["queue"], active, bool(active and job[2].done()),
                      bool(entry.get("ticket")) and entry.get("fingerprint") == state["wanted"].get("activity"),
                      bool(entry.get("error")), state.get("retry_after", 0),
                      bool(job and not active), bool(state.get("raster_running")))
            if trace.last_state != status:
                trace.last_state = status
                trace.emit("activity", "QUEUE_STATE", generation=generation,
                           visible=status[1], queued=status[2], running=status[3],
                           worker_done=status[4], current=status[5], cache_error=status[6],
                           retry_ms=max(0, round((status[7] - monotonic()) * 1000)),
                           other_running=status[8], raster_running=status[9])

    original_acquire = ui._PREVIEW_SLOT.acquire

    @wraps(original_acquire)
    def acquire(*args, **kwargs):
        granted = original_acquire(*args, **kwargs)
        sample = selected.get()
        caller = sys._getframe(1)
        if sample and caller.f_code is original_advance.__code__:
            trace, generation = sample
            section = "activity" if caller.f_locals.get("ready") == "activity" else "other"
            trace.emit("activity", "PREVIEW_SLOT", generation=generation, section=section, granted=bool(granted))
        return granted

    original_headroom = render.memory_headroom

    @wraps(original_headroom)
    def headroom():
        value = original_headroom()
        worker = in_worker.get()
        if worker is not None:
            worker["headroom"] = value
        return value

    def watch_busy(cls):
        original = cls.__init__

        @wraps(original)
        def record(exc, *args, **kwargs):
            worker = in_worker.get()
            if worker is not None:
                frame = sys._getframe(1)
                worker["busy"] = True
                trace, generation = worker["sample"]
                # All reason values are internal code locations or fixed types.
                # Do not serialize exception text or any request/fixture input.
                trace.emit("activity", "ADMISSION_BUSY", generation=generation, kind=cls.__name__,
                           module=basename(frame.f_code.co_filename), line=frame.f_lineno,
                           operation=frame.f_code.co_name, section=worker["section"],
                           headroom_bytes=worker.get("headroom"))
            original(exc, *args, **kwargs)
        cls.__init__ = record

    original_worker = ui._build_preview_entry

    @wraps(original_worker)
    def worker(draft, section_key, *args, **kwargs):
        sample = selected.get()
        if sample is None:
            return original_worker(draft, section_key, *args, **kwargs)
        trace, generation = sample
        section = "activity" if section_key == "activity" else "other"
        state = {"sample": sample, "section": section, "busy": False}
        token = in_worker.set(state)
        trace.emit("activity", "WORKER_START", generation=generation, section=section)
        try:
            result = original_worker(draft, section_key, *args, **kwargs)
            if result.get("busy"):
                outcome = "admission_busy" if state["busy"] else "obsolete"
            else:
                outcome = "ticket" if result.get("ticket") else "error"
            trace.emit("activity", "WORKER_RESULT", generation=generation, section=section,
                       outcome=outcome, headroom_bytes=state.get("headroom"))
            return result
        finally:
            in_worker.reset(token)

    for error in (render.RenderBusy, QueueBusy, OfficeLaneBusy, OfficeCleanupPending):
        watch_busy(error)
    ui._advance_preview_queue = advance
    ui._PREVIEW_SLOT.acquire = acquire
    ui._build_preview_entry = worker
    render.memory_headroom = headroom


def main():
    from scripts.workspace_browser_observations import require_synthetic_root
    require_synthetic_root(os.environ.get("EPC_DATA_DIR", ""))
    if os.environ.get("EPC_MONTHLY_PAGED_EDITOR") != "0" or version("streamlit") != "1.61.1":
        raise RuntimeError("The preview trace requires the pinned scrolling synthetic fixture.")
    from streamlit.runtime.app_session import AppSession
    from streamlit.web.cli import main as streamlit_main
    install_activity(install(AppSession))
    # Docker exposes this disposable instance only through host loopback.
    port = os.environ.get("QA_PREVIEW_TRACE_PORT", "8501")
    if port not in {"8501", "8534"}:
        raise ValueError("Unexpected synthetic fixture port.")
    sys.argv = ["streamlit", "run", "tests/fixtures/workspaces/monthly_app.py",
                "--server.address", "0.0.0.0" if port == "8501" else "127.0.0.1",
                "--server.port", port, "--server.headless", "true", "--server.fileWatcherType", "none",
                "--browser.gatherUsageStats", "false"]
    streamlit_main()


if __name__ == "__main__":
    main()
