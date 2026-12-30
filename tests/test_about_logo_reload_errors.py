"""Only a bounded cancellation during this harness's own reload is separate."""
import pytest

from scripts.qa_about_logo_refresh import BrowserErrors


class ReloadingPage:
    def __init__(self, recorder, *messages):
        self.recorder = recorder
        self.messages = messages

    def reload(self):
        for message in self.messages:
            self.recorder.observe(RuntimeError(message))


@pytest.mark.parametrize('message', ['EncodingError: Loading was canceled.', 'EncodingError: Loading error.'])
def test_webkit_cancel_is_recorded_and_bounded_by_actual_reload(message):
    recorder = BrowserErrors('playwright-webkit')
    recorder.reload(ReloadingPage(recorder, message), 'recovery')
    recorder.assert_clean()
    assert recorder.reload_count == 1
    assert recorder.navigation_cancellations[0]['stage'] == 'recovery: browser reload'

    recorder.observe(RuntimeError(message))
    with pytest.raises(AssertionError):
        recorder.assert_clean()  # Identical error after the reload is an app error.


@pytest.mark.parametrize('engine,message', [
    ('chromium', 'EncodingError: Loading was canceled.'),
    ('chromium', 'EncodingError: Loading error.'),
    ('playwright-webkit', 'EncodingError: Failed to decode image.'),
    ('playwright-webkit', 'TypeError: Failed to fetch'),
])
def test_other_browser_errors_still_fail_during_reload(engine, message):
    recorder = BrowserErrors(engine)
    recorder.reload(ReloadingPage(recorder, message), 'passive')
    with pytest.raises(AssertionError):
        recorder.assert_clean()


def test_multiple_cancellations_for_one_reload_still_fail():
    recorder = BrowserErrors('playwright-webkit')
    message = 'EncodingError: Loading was canceled.'
    recorder.reload(ReloadingPage(recorder, message, message), 'recovery')
    with pytest.raises(AssertionError):
        recorder.assert_clean()


def test_failed_reload_does_not_leave_cancellation_exception_enabled():
    recorder = BrowserErrors('playwright-webkit')

    class FailedPage:
        def reload(self):
            raise RuntimeError('reload failed')

    with pytest.raises(RuntimeError, match='reload failed'):
        recorder.reload(FailedPage(), 'recovery')
    recorder.observe(RuntimeError('EncodingError: Loading was canceled.'))
    with pytest.raises(AssertionError):
        recorder.assert_clean()
