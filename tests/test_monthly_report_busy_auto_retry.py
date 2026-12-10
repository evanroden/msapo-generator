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


def test_long_refused_attempt_leaves_idle_interval_before_next_retry(monkeypatch):
    """The admission timeout itself must not consume the next backoff."""
    from app import monthly_report_busy_ui as busy
    clock = {"now": 100.0}

    def failed_attempt():
        clock["now"] += 10.0

    monkeypatch.setattr(busy, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(busy, "_test_failed_attempt", failed_attempt, raising=False)
    app = AppTest.from_string("""
import streamlit as st
from app import monthly_report_busy_ui as busy
state = st.session_state
state.setdefault("choice", "kept")
if state.pop("review_comparison_retry", None) == "scope-1":
    state["attempts"] = state.get("attempts", 0) + 1
    busy._test_failed_attempt()
busy.auto_retry_when_free("review_comparison_retry", "scope-1")
""").run()
    assert not app.exception
    clock["now"] += busy.AUTO_RETRY_AFTER_SECONDS + 0.1
    app.run()
    assert not app.exception
    assert app.session_state["attempts"] == 1
    assert app.session_state["review_comparison_retry_wait_since"] == clock["now"]
    clock["now"] += 2 * busy.AUTO_RETRY_AFTER_SECONDS - 0.1
    app.run()
    assert not app.exception
    assert app.session_state["attempts"] == 1
    clock["now"] += 0.2
    app.run()
    assert not app.exception
    assert app.session_state["attempts"] == 2
    assert app.session_state["choice"] == "kept"


def test_new_review_scope_gets_its_own_retry_budget(monkeypatch):
    from app import monthly_report_busy_ui as busy
    monkeypatch.setattr(busy, "monotonic", lambda: 100.0)
    app = AppTest.from_string(SCRIPT)
    app.session_state["review_comparison_retry_wait_scope"] = "previous-scope"
    app.session_state["review_comparison_retry_wait_since"] = 0.0
    app.session_state["review_comparison_retry_wait_tries"] = busy.AUTO_RETRY_LIMIT
    app.session_state["review_comparison_retry_wait_pending"] = True
    app.run()
    assert not app.exception
    assert app.session_state["review_comparison_retry_wait_scope"] == "scope-1"
    assert app.session_state["review_comparison_retry_wait_since"] == 100.0
    assert "review_comparison_retry_wait_tries" not in app.session_state
    assert "review_comparison_retry_wait_pending" not in app.session_state
    assert "review_comparison_retry" not in app.session_state
