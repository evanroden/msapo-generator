"""Release one staged Streamlit upload when its exact owner is still present.

Streamlit's in-memory manager retains uploaded bytes after the app has staged
them. This narrowly scoped optimization only supports the pinned manager
implementation; unknown versions and nonstandard managers keep their normal
behavior. No source bytes are released before durable staging succeeds.
"""
from __future__ import annotations

import hashlib

import streamlit as st
try:
    from streamlit.runtime.memory_uploaded_file_manager import MemoryUploadedFileManager
    from streamlit.runtime.scriptrunner import get_script_run_ctx
    from streamlit.runtime.uploaded_file_manager import UploadedFile, UploadedFileRec
except (ImportError, AttributeError):
    MemoryUploadedFileManager = UploadedFile = UploadedFileRec = None
    get_script_run_ctx = None


def capture_uploaded_record(upload):
    """Capture this session's immutable record, or decline the optimization."""
    if (st.__version__ != "1.61.1" or get_script_run_ctx is None
            or type(upload) is not UploadedFile):
        return None
    context = get_script_run_ctx(suppress_warning=True)
    if context is None or type(getattr(context, "uploaded_file_mgr", None)) is not MemoryUploadedFileManager:
        return None
    manager = context.uploaded_file_mgr
    try:
        records = manager.get_files(context.session_id, [upload.file_id])
    except (AttributeError, OSError, TypeError):
        return None
    if len(records) != 1 or type(records[0]) is not UploadedFileRec:
        return None
    return manager, context.session_id, upload.file_id, records[0]


def release_captured_record(captured, digest):
    """Release only the captured, unchanged record under its manager lock.

    Comparing object identity and the verified digest prevents a later upload
    from being retired, even if a file ID were reused. Mutating the manager
    under its own lock preserves the same statistics as its remove_file method.
    """
    if captured is None:
        return False
    manager, session_id, file_id, original = captured
    if st.__version__ != "1.61.1" or type(manager) is not MemoryUploadedFileManager:
        return False
    try:
        with manager._lock:
            session = manager.file_storage.get(session_id)
            current = session.get(file_id) if session is not None else None
            if (current is not original or type(current.data) is not bytes
                    or not isinstance(manager._total_bytes, int)
                    or not isinstance(manager._file_count, int)
                    or manager._file_count < 1
                    or manager._total_bytes < len(current.data)
                    or hashlib.sha256(current.data).hexdigest() != digest):
                return False
            del session[file_id]
            manager._total_bytes -= len(current.data)
            manager._file_count -= 1
        return True
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        # This is optional memory reclamation, never a reason to lose or
        # reject a successfully staged and durable report.
        return False
