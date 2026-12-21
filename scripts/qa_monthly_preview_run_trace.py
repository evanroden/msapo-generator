"""Start the marked localhost-only Monthly test fixture with bounded run receipts."""
from __future__ import annotations

from functools import wraps
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys
from threading import Lock
from time import monotonic_ns
from weakref import WeakKeyDictionary

EVENTS = frozenset({"SCRIPT_STARTED", "SCRIPT_STOPPED_FOR_RERUN", "SCRIPT_STOPPED_WITH_SUCCESS",
                    "SCRIPT_STOPPED_WITH_COMPILE_ERROR", "FRAGMENT_STOPPED_WITH_SUCCESS", "SHUTDOWN"})


def install(session_class):
    owners = WeakKeyDictionary()
    lock = Lock()
    sequence = session_sequence = 0

    def emit(session, stage, event, **extra):
        nonlocal sequence, session_sequence
        try:
            with lock:
                if sequence >= 800:
                    return
                if session not in owners:
                    session_sequence += 1
                    owners[session] = session_sequence
                sequence += 1
                receipt = {"seq": sequence, "monotonic_ns": monotonic_ns(),
                           "session_number": owners[session], "stage": stage, "event": event, **extra}
                print("MSAPO_PREVIEW_RUN " + json.dumps(receipt, separators=(",", ":")), flush=True)
        except (OSError, ValueError, TypeError):
            pass  # Diagnostics cannot change a script event or gate result.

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


def main():
    from scripts.workspace_browser_observations import require_synthetic_root
    require_synthetic_root(os.environ.get("EPC_DATA_DIR", ""))
    if os.environ.get("EPC_MONTHLY_PAGED_EDITOR") != "0" or version("streamlit") != "1.61.1":
        raise RuntimeError("The preview trace requires the pinned scrolling synthetic fixture.")
    from streamlit.runtime.app_session import AppSession
    from streamlit.web.cli import main as streamlit_main
    install(AppSession)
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
