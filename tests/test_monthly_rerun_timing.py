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
    assert set(data) == {"total_run_ms", "sections_ms", "session_state"}
    assert set(data["sections_ms"]) == {"section:cover", "section:activity"}
    assert data["total_run_ms"] >= 0
    assert data["session_state"]["total_bytes"] >= 5000
    assert data["session_state"]["largest"][0]["key"] == "big"
    assert "body" not in json.dumps(data)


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
    assert any("section:x" in r.getMessage() for r in caplog.records)
