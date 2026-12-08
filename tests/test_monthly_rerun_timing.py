import logging

from app import monthly_rerun_timing as timing


def test_silent_and_untimed_by_default(monkeypatch, caplog):
    monkeypatch.delenv("MSAPO_RERUN_TIMING", raising=False)
    with caplog.at_level(logging.DEBUG, logger="msapo.rerun_timing"):
        with timing.timed("section:cover"):
            pass
    assert not caplog.records


def test_enabled_logs_label_and_milliseconds_only(monkeypatch, caplog):
    monkeypatch.setenv("MSAPO_RERUN_TIMING", "1")
    with caplog.at_level(logging.DEBUG, logger="msapo.rerun_timing"):
        with timing.timed("section:cover"):
            pass

        @timing.timed_run("total_run")
        def run():
            return 5
        assert run() == 5
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 2
    assert messages[0].startswith("rerun_timing section:cover ") and messages[0].endswith(" ms")
    assert messages[1].startswith("rerun_timing total_run ")


def test_exception_still_propagates_and_is_timed(monkeypatch, caplog):
    monkeypatch.setenv("MSAPO_RERUN_TIMING", "1")
    try:
        with timing.timed("section:x"):
            raise ValueError("boom")
    except ValueError:
        pass
    assert any("section:x" in r.getMessage() for r in caplog.records)
