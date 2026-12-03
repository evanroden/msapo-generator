"""Issue #22 coverage: 401, 429, 529 handling and oversized OCR input."""

import anthropic
import httpx
import pytest

from app import api_retry


def _status_error(code: int) -> anthropic.APIStatusError:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx.Response(code, request=request)
    return anthropic.APIStatusError("error", response=response, body=None)


def _run(monkeypatch, errors, attempts=3):
    """Call request_with_retry with a scripted sequence of errors, then success."""
    sleeps = []
    monkeypatch.setattr(api_retry.time, "sleep", sleeps.append)
    monkeypatch.setattr(api_retry.random, "uniform", lambda *_: 1.0)
    queue = list(errors)
    calls = []

    def operation(_timeout):
        calls.append(True)
        if queue:
            raise queue.pop(0)
        return "ok"

    result = api_retry.request_with_retry(
        operation, until=api_retry.time.monotonic() + 600, attempts=attempts
    )
    return result, len(calls), sleeps


def test_401_is_not_retried(monkeypatch):
    with pytest.raises(anthropic.APIStatusError):
        _run(monkeypatch, [_status_error(401), _status_error(401)])


def test_401_fails_on_first_attempt_without_sleeping(monkeypatch):
    sleeps = []
    monkeypatch.setattr(api_retry.time, "sleep", sleeps.append)

    def operation(_timeout):
        raise _status_error(401)

    with pytest.raises(anthropic.APIStatusError):
        api_retry.request_with_retry(
            operation, until=api_retry.time.monotonic() + 600
        )
    assert sleeps == []


def test_429_is_retried_then_succeeds(monkeypatch):
    result, calls, sleeps = _run(monkeypatch, [_status_error(429)])
    assert result == "ok"
    assert calls == 2
    assert len(sleeps) == 1


def test_529_overloaded_is_retried_then_succeeds(monkeypatch):
    result, calls, sleeps = _run(monkeypatch, [_status_error(529)])
    assert result == "ok"
    assert calls == 2
    assert len(sleeps) == 1


def test_529_repeated_gives_up_after_bounded_attempts(monkeypatch):
    with pytest.raises(anthropic.APIStatusError):
        _run(
            monkeypatch,
            [_status_error(529), _status_error(529), _status_error(529)],
            attempts=3,
        )


def test_529_respects_operation_deadline(monkeypatch):
    monkeypatch.setattr(api_retry.time, "sleep", lambda _s: None)
    clock = [0.0]
    monkeypatch.setattr(api_retry.time, "monotonic", lambda: clock[0])

    def operation(_timeout):
        clock[0] += 1000.0
        raise _status_error(529)

    with pytest.raises(TimeoutError):
        api_retry.request_with_retry(operation, until=10.0)


# --- Oversized OCR input -----------------------------------------------------
# These check for a page/byte cap in the OCR path. If no cap exists yet, these
# fail on purpose and show the gap. Adjust the import names to the real cap
# once one is added.

def test_oversized_quote_text_is_rejected_before_any_api_call(monkeypatch):
    from app import quote_analyzer

    calls = []
    monkeypatch.setattr(
        quote_analyzer,
        "_call_api_with_retry",
        lambda *_a, **_k: calls.append(True) or "{}",
    )
    huge = "x" * (5 * 1024 * 1024)
    with pytest.raises(ValueError):
        quote_analyzer.analyze_quote(huge)
    assert calls == []


@pytest.mark.parametrize("unit", ["x", "é"])
def test_quote_boundary_counts_utf8_bytes_before_client_creation(monkeypatch, unit):
    from app import quote_analyzer

    limit = 256 * 1024
    at_limit = unit * (limit // len(unit.encode("utf-8")))
    calls = []

    class ReachedClient(Exception):
        pass

    def stop_before_client_creation(*_args, **_kwargs):
        calls.append(True)
        raise ReachedClient

    monkeypatch.setattr(quote_analyzer, "make_client", stop_before_client_creation)

    with pytest.raises(ValueError, match="Quote text exceeds 256 KiB"):
        quote_analyzer.analyze_quote(at_limit + "x")
    assert calls == []

    with pytest.raises(ReachedClient):
        quote_analyzer.analyze_quote(at_limit)
    assert calls == [True]
