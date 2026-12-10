import json
import logging
import re
from html import unescape

from streamlit.testing.v1 import AppTest

from app import monthly_rerun_timing as timing

APP = '''
import streamlit as st
from app import monthly_rerun_timing as t
st.session_state["big"] = "x" * 5000
with t.timed_page_run("total_run"):
    with t.timed("section:cover"):
        st.write("body")
    with t.timed("section:activity"):
        pass
'''


def _payload(app):
    hits = [m.value for m in app.markdown if 'id="msapo-rerun-timing"' in m.value]
    if not hits:
        return None
    return json.loads(unescape(re.search(r'data-timing="([^"]*)"', hits[0]).group(1)))


def test_off_by_default_no_element_no_log(monkeypatch, caplog):
    monkeypatch.delenv("MSAPO_RERUN_TIMING", raising=False)
    with caplog.at_level(logging.DEBUG, logger="msapo.rerun_timing"):
        app = AppTest.from_string(APP).run()
    assert not app.exception
    assert _payload(app) is None and not caplog.records


def test_query_param_enables_hidden_element_with_numbers_only(monkeypatch):
    monkeypatch.delenv("MSAPO_RERUN_TIMING", raising=False)
    app = AppTest.from_string(APP)
    app.query_params["rerun_timing"] = "1"
    app.run()
    assert not app.exception
    data = _payload(app)
    assert set(data) == {"total_run_ms", "sections_ms", "other_ms", "run_number"}
    assert set(data["sections_ms"]) == {"section:cover", "section:activity"}
    assert data["total_run_ms"] >= 0
    assert data["run_number"] == 1
    assert data["other_ms"] == {}
    assert "big" not in json.dumps(data)
    assert "body" not in json.dumps(data)
    app.run()
    assert _payload(app)["run_number"] == 2


def test_other_value_stays_off(monkeypatch):
    monkeypatch.delenv("MSAPO_RERUN_TIMING", raising=False)
    app = AppTest.from_string(APP)
    app.query_params["rerun_timing"] = "0"
    app.run()
    assert _payload(app) is None


def test_env_var_still_enables_and_logs(monkeypatch, caplog):
    monkeypatch.setenv("MSAPO_RERUN_TIMING", "1")
    with caplog.at_level(logging.DEBUG, logger="msapo.rerun_timing"):
        app = AppTest.from_string(APP).run()
    assert _payload(app) is not None
    messages = [r.getMessage() for r in caplog.records]
    assert any(m.startswith("rerun_timing section:cover ") for m in messages)
    assert any(m.startswith("rerun_timing total_run ") for m in messages)


def test_exception_propagates_and_is_timed(monkeypatch, caplog):
    monkeypatch.setenv("MSAPO_RERUN_TIMING", "1")
    try:
        with timing.timed("section:x"):
            raise ValueError("boom")
    except ValueError:
        pass
    assert any("section:other" in r.getMessage() for r in caplog.records)


def test_opt_in_does_not_serialize_session_values_or_emit_custom_keys(monkeypatch, caplog):
    monkeypatch.delenv("MSAPO_RERUN_TIMING", raising=False)
    app = AppTest.from_string("""
import streamlit as st
from app import monthly_rerun_timing as t
calls = []
class CannotSerialize:
    def __reduce__(self):
        calls.append(True)
        raise AssertionError("diagnostic must not serialize session values")
st.session_state["private-synthetic-widget-key"] = CannotSerialize()
with t.timed_page_run():
    with t.timed("section:synthetic-private-custom-key"):
        pass
    with t.timed("section:another-synthetic-private-key"):
        pass
assert not calls, "diagnostic tried to serialize a session value"
""")
    app.query_params["rerun_timing"] = "1"
    with caplog.at_level(logging.DEBUG, logger="msapo.rerun_timing"):
        app.run()
    assert not app.exception
    data = _payload(app)
    assert set(data["sections_ms"]) == {"section:other"}
    assert "private" not in json.dumps(data)
    assert all("private" not in rec.getMessage() for rec in caplog.records)


def test_interrupted_run_does_not_emit_completed_receipt(monkeypatch):
    monkeypatch.setenv("MSAPO_RERUN_TIMING", "1")
    app = AppTest.from_string("""
import streamlit as st
from app import monthly_rerun_timing as t
with t.timed_page_run():
    st.stop()
""").run()
    assert not app.exception
    assert _payload(app) is None
