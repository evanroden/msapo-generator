"""A capacity-limited starting review retries itself, boundedly, and keeps its choices."""
from streamlit.testing.v1 import AppTest

SCRIPT = '''
import streamlit as st
from app import monthly_report_busy_ui as busy
st.session_state.setdefault("choice", "kept")
busy.auto_retry_when_free("review_comparison_retry", "scope-1")
'''


def test_auto_retry_waits_then_requests_retry_for_same_scope(monkeypatch):
    from app import monthly_report_busy_ui as busy
    clock = {"now": 100.0}
    monkeypatch.setattr(busy, "monotonic", lambda: clock["now"])
    app = AppTest.from_string(SCRIPT).run()
    assert not app.exception
    # First render only records when the wait started.
    assert "review_comparison_retry" not in app.session_state
    clock["now"] += busy.AUTO_RETRY_AFTER_SECONDS + 0.1
    app.run()
    assert app.session_state["review_comparison_retry"] == "scope-1"
    assert app.session_state["choice"] == "kept"


def test_auto_retry_is_bounded(monkeypatch):
    from app import monthly_report_busy_ui as busy
    monkeypatch.setattr(busy, "monotonic", lambda: 10 ** 6)
    app = AppTest.from_string(SCRIPT)
    app.session_state["review_comparison_retry_wait_since"] = 0.0
    app.session_state["review_comparison_retry_wait_tries"] = busy.AUTO_RETRY_LIMIT
    app.run()
    assert "review_comparison_retry" not in app.session_state


def test_clear_auto_retry_resets_wait():
    from app import monthly_report_busy_ui as busy
    app = AppTest.from_string('''
import streamlit as st
from app import monthly_report_busy_ui as busy
st.session_state["k_wait_since"] = 1.0
st.session_state["k_wait_tries"] = 5
busy.clear_auto_retry("k")
''').run()
    assert "k_wait_since" not in app.session_state and "k_wait_tries" not in app.session_state
