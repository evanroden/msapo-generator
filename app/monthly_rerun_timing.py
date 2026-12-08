"""Opt-in server-log timing of a Streamlit run. Set MSAPO_RERUN_TIMING=1.

Logs numbers and section keys only, never report content, and shows nothing
in the page.
"""
import logging
import os
from contextlib import contextmanager
from functools import wraps
from time import perf_counter

LOGGER = logging.getLogger("msapo.rerun_timing")


def enabled():
    return os.environ.get("MSAPO_RERUN_TIMING", "").strip() == "1"


@contextmanager
def timed(label):
    if not enabled():
        yield
        return
    start = perf_counter()
    try:
        yield
    finally:
        LOGGER.warning("rerun_timing %s %.1f ms", label, (perf_counter() - start) * 1000)


def timed_run(label):
    """Time a whole function call under a fixed label."""
    def decorate(function):
        @wraps(function)
        def wrapper(*args, **kwargs):
            with timed(label):
                return function(*args, **kwargs)
        return wrapper
    return decorate
